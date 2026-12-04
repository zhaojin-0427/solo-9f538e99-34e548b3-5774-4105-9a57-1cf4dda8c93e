"""双色提花返工 Flask 应用。

防陈旧结果机制
==============
每个图样有单调递增的 version：任何会改变指引的操作（录入/拆除实录、改浮线
限制）都会使 version+1，并清空已采纳的旧方案。后台求解任务提交时记录当时的
version 与图样独立的 solve_seq，完成后只有 version 仍一致、且没有被更新一次
求解取代，才写入结果；前端按图样分别缓存状态、分别轮询，迟到的旧结果不会
恢复旧指引，也不会串到另一幅正在查看的图样上。
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor

from flask import Flask, jsonify, render_template, request

from . import db as dbmod
from .solver import (
    GridError,
    SolveError,
    gaps_from_mask,
    grid_symbols,
    legal_tuck_gaps,
    mask_from_gaps,
    parse_grid,
    row_segments,
    solve,
)

DB_PATH = os.environ.get("JACQUARD_DB", os.path.join(os.getcwd(), "data", "jacquard.db"))
# 模拟求解耗时（秒），仅用于演示/测试“求解期间交错报拆”，默认不延时
SOLVE_DELAY = float(os.environ.get("SOLVE_DELAY", "0"))

executor = ThreadPoolExecutor(max_workers=4)
_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()


def create_app() -> Flask:
    app = Flask(__name__)
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    dbmod.init_db(DB_PATH)

    # ---------- 序列化 ----------
    def pattern_state(conn, pid: int) -> dict:
        pat = dbmod.get_pattern(conn, pid)
        if pat is None:
            raise KeyError(pid)
        grid = parse_grid(pat["grid_text"])
        records = dbmod.get_records(conn, pid)
        masks = [records.get(r, 0) for r in range(pat["height"])]
        rows = []
        for r, row in enumerate(grid):
            segs = row_segments(row)
            rows.append({
                "index": r,
                "cells": row,
                "segments": [[a, b] for a, b in segs],
                "legal_gaps": legal_tuck_gaps(row),
                "recorded_gaps": gaps_from_mask(masks[r], pat["width"]),
                "recorded_mask": masks[r],
                "woven": r in records,
            })
        woven_count = len(records)
        sol_row = dbmod.get_solution(conn, pid)
        return {
            "id": pid,
            "grid_text": pat["grid_text"],
            "grid": grid,
            "symbols": pat["symbols"],
            "width": pat["width"],
            "height": pat["height"],
            "max_float": pat["max_float"],
            "version": pat["version"],
            "rows": rows,
            "woven_count": woven_count,
            "solution": sol_row,
        }

    # ---------- 后台任务 ----------
    def run_job(job_id: str, pid: int, snapshot: dict, version: int) -> None:
        delay = SOLVE_DELAY
        if delay > 0:
            time.sleep(delay)
        try:
            result = solve(snapshot["grid"], snapshot["limit"],
                           snapshot["masks"], snapshot["woven"])
            with closing(dbmod.get_db(DB_PATH)) as conn:
                # 以写事务收紧“核对版本 + 落库”的窗口：录入/报拆无法插在中间，
                # 保证落库的方案一定属于当时的最新状态。
                conn.execute("BEGIN IMMEDIATE")
                pat = dbmod.get_pattern(conn, pid)
                stale = pat is None or pat["version"] != version
                superseded = pat is not None and pat["solve_seq"] != snapshot["seq"]
                saved = not stale and not superseded
                if saved:
                    dbmod.save_solution(conn, pid, version, result, commit=False)
                conn.commit()
                if saved:
                    pat = dbmod.get_pattern(conn, pid)
                cur_version = None if pat is None else pat["version"]
                cur_seq = None if pat is None else pat["solve_seq"]
            status = "stale" if stale else ("superseded" if superseded else "done")
            with _jobs_lock:
                _jobs[job_id].update(
                    status=status,
                    result=result,
                    saved=saved,
                    current_version=cur_version,
                    current_solve_seq=cur_seq,
                )
        except Exception as exc:  # pragma: no cover - 防御性
            with _jobs_lock:
                _jobs[job_id].update(status="error", error=str(exc))

    def enqueue_solve(conn, pid: int) -> str:
        # 每个图样有独立的 solve_seq（存在图样行上，按图样隔离）。
        # 新提交使旧任务的输出失效：旧任务即使算完也只会记为 superseded，不落库。
        seq = dbmod.bump_solve_seq(conn, pid)
        state = pattern_state(conn, pid)
        version = state["version"]
        job_id = f"p{pid}-s{seq}-{uuid.uuid4().hex[:8]}"
        snapshot = {
            "grid": state["grid"],
            "limit": state["max_float"],
            "masks": [r["recorded_mask"] for r in state["rows"]],
            "woven": [r["woven"] for r in state["rows"]],
            "seq": seq,
        }
        with _jobs_lock:
            _jobs[job_id] = {"id": job_id, "pattern_id": pid, "version": version,
                             "solve_seq": seq, "status": "running"}
            # 每个图样只保留最近若干已完成任务，避免内存无限增长
            finished = [j for j in _jobs.values()
                        if j["pattern_id"] == pid and j["status"] != "running"]
            for old in sorted(finished, key=lambda j: j["solve_seq"])[:-20]:
                _jobs.pop(old["id"], None)
        executor.submit(run_job, job_id, pid, snapshot, version)
        return job_id

    def latest_job(conn, pid: int) -> dict | None:
        """该图样最近一次提交的求解任务（换回原图时续查进度用）。

        以该图样当前的 solve_seq 为准；没有 solve_seq 时退化为该图样最新的任务。
        """
        seq = None
        if conn is not None:
            pat = dbmod.get_pattern(conn, pid)
            if pat is None:
                return None
            seq = pat["solve_seq"]
        with _jobs_lock:
            match = None
            for job in _jobs.values():
                if job["pattern_id"] != pid:
                    continue
                if seq is not None and job["solve_seq"] != seq:
                    continue
                if match is None or job["solve_seq"] > match["solve_seq"]:
                    match = job
            return dict(match) if match is not None else None

    # ---------- 页面 ----------
    def _job_snapshot(job_id: str) -> dict | None:
        with _jobs_lock:
            job = _jobs.get(job_id)
            return dict(job) if job is not None else None

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/patterns")
    def api_list():
        with closing(dbmod.get_db(DB_PATH)) as conn:
            pats = dbmod.list_patterns(conn)
            for p in pats:
                job = latest_job(conn, p["id"])
                p["job_status"] = None if job is None else job["status"]
                p["job_id"] = None if job is None else job["id"]
            return jsonify({"patterns": pats})

    @app.post("/api/patterns")
    def api_create():
        data = request.get_json(force=True, silent=True) or {}
        text = data.get("grid_text", "")
        try:
            grid = parse_grid(text)
            symbols = grid_symbols(text)
            limit = int(data.get("max_float", 2))
            if limit < 1:
                raise SolveError("浮线最长跨针数必须为正整数")
        except (GridError, SolveError, TypeError, ValueError) as exc:
            return jsonify({"error": str(exc)}), 400
        with closing(dbmod.get_db(DB_PATH)) as conn:
            pid = dbmod.create_pattern(conn, text, grid, symbols, limit)
            return jsonify(pattern_state(conn, pid)), 201

    @app.get("/api/patterns/<int:pid>")
    def api_get(pid: int):
        with closing(dbmod.get_db(DB_PATH)) as conn:
            try:
                return jsonify(pattern_state(conn, pid))
            except KeyError:
                return jsonify({"error": "图样不存在"}), 404

    @app.patch("/api/patterns/<int:pid>/limit")
    def api_limit(pid: int):
        data = request.get_json(force=True, silent=True) or {}
        try:
            limit = int(data.get("max_float"))
            if limit < 1:
                raise SolveError("浮线最长跨针数必须为正整数")
        except (SolveError, TypeError, ValueError):
            return jsonify({"error": "浮线最长跨针数必须为正整数"}), 400
        with closing(dbmod.get_db(DB_PATH)) as conn:
            if dbmod.get_pattern(conn, pid) is None:
                return jsonify({"error": "图样不存在"}), 404
            conn.execute("DELETE FROM solutions WHERE pattern_id=?", (pid,))
            dbmod.update_max_float(conn, pid, limit)
            return jsonify(pattern_state(conn, pid))

    @app.post("/api/patterns/<int:pid>/rows/<int:r>/record")
    def api_record(pid: int, r: int):
        data = request.get_json(force=True, silent=True) or {}
        gaps = data.get("gaps", [])
        if not isinstance(gaps, list) or not all(isinstance(g, int) for g in gaps):
            return jsonify({"error": "gaps 必须为整数数组（针缝编号）"}), 400
        with closing(dbmod.get_db(DB_PATH)) as conn:
            pat = dbmod.get_pattern(conn, pid)
            if pat is None:
                return jsonify({"error": "图样不存在"}), 404
            if r < 0 or r >= pat["height"]:
                return jsonify({"error": f"行号超出范围 0..{pat['height'] - 1}"}), 400
            records = dbmod.get_records(conn, pid)
            # 逐行连续录入：只能录首条未织行，防止出现实录空洞
            if r not in records and r != len(records):
                return jsonify({
                    "error": f"需从首行起逐行连续录入：下一条应录第 {len(records)} 行，"
                             f"不能跳过中间行直接录第 {r} 行"
                }), 400
            grid = parse_grid(pat["grid_text"])
            try:
                mask = mask_from_gaps(gaps, pat["width"])
            except SolveError as exc:
                return jsonify({"error": str(exc)}), 400
            legal = sum(1 << (g - 1) for g in legal_tuck_gaps(grid[r]))
            # 只拒绝物理上不可能的录入：段边界是天然固线点、缝编号超出针幅。
            # 浮线超限、相邻行同缝等“返工理由”允许如实记录，由求解器判定拆除。
            if mask & ~legal:
                return jsonify({"error": "该针缝是色段边界（天然固线点）或在针幅外，不能藏线"}), 400
            conn.execute("DELETE FROM solutions WHERE pattern_id=?", (pid,))
            dbmod.upsert_record(conn, pid, r, mask)
            return jsonify(pattern_state(conn, pid))

    @app.post("/api/patterns/<int:pid>/unravel")
    def api_unravel(pid: int):
        """从末行逐行报拆：移除最大行号的一条实录。"""
        with closing(dbmod.get_db(DB_PATH)) as conn:
            pat = dbmod.get_pattern(conn, pid)
            if pat is None:
                return jsonify({"error": "图样不存在"}), 404
            records = dbmod.get_records(conn, pid)
            if not records:
                return jsonify({"error": "没有可拆除的已织行"}), 409
            last = max(records)
            conn.execute("DELETE FROM solutions WHERE pattern_id=?", (pid,))
            dbmod.delete_record(conn, pid, last)
            return jsonify({"unraveled_row": last, **pattern_state(conn, pid)})

    @app.post("/api/patterns/<int:pid>/solve")
    def api_solve(pid: int):
        with closing(dbmod.get_db(DB_PATH)) as conn:
            if dbmod.get_pattern(conn, pid) is None:
                return jsonify({"error": "图样不存在"}), 404
            job_id = enqueue_solve(conn, pid)
            job = _job_snapshot(job_id)
            state = pattern_state(conn, pid)
        return jsonify({"job_id": job_id, "job": job, "state": state}), 202

    @app.get("/api/jobs/<job_id>")
    def api_job(job_id: str):
        with _jobs_lock:
            job = _jobs.get(job_id)
            if job is None:
                return jsonify({"error": "任务不存在"}), 404
            return jsonify(dict(job))

    @app.get("/api/patterns/<int:pid>/solve-status")
    def api_solve_status(pid: int):
        """换回原图时续查该图样最近一次求解的进度/方案。

        返回 job（若有后台任务）与图样当前状态；方案是否有效由前端按
        solution.version == version 判定，有效则直接显示，无需重算。
        """
        with closing(dbmod.get_db(DB_PATH)) as conn:
            if dbmod.get_pattern(conn, pid) is None:
                return jsonify({"error": "图样不存在"}), 404
            return jsonify({"pattern_id": pid,
                            "job": latest_job(conn, pid),
                            "state": pattern_state(conn, pid)})

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
