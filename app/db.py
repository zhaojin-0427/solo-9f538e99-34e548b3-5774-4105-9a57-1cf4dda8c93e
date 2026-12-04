"""SQLite 持久化：图样、实织藏线实录、最新一次计算方案。

版本号 version 随任何会改变指引的操作（新建图样、改限制、录入/拆除实录）递增，
用于前端和后台求解任务识别“迟到结果”：方案只在版本匹配时才被采纳。
solve_seq 是每个图样独立的求解序号，新提交求解会使其 +1，旧任务据此判定自己
已被取代（不能覆盖新任务的方案）。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS patterns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    grid_text TEXT NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    symbols TEXT NOT NULL,
    max_float INTEGER NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    solve_seq INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS records (
    pattern_id INTEGER NOT NULL,
    row_index INTEGER NOT NULL,
    mask INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (pattern_id, row_index),
    FOREIGN KEY (pattern_id) REFERENCES patterns(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS solutions (
    pattern_id INTEGER PRIMARY KEY,
    version INTEGER NOT NULL,
    payload TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (pattern_id) REFERENCES patterns(id) ON DELETE CASCADE
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_db(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(path: str) -> None:
    conn = get_db(path)
    try:
        conn.executescript(SCHEMA)
        # 轻量迁移：旧库补 solve_seq 列（逐图样独立求解序号）
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(patterns)")}
        if "solve_seq" not in cols:
            conn.execute("ALTER TABLE patterns ADD COLUMN solve_seq INTEGER NOT NULL DEFAULT 0")
        conn.commit()
    finally:
        conn.close()


def create_pattern(conn: sqlite3.Connection, grid_text: str, grid: list[list[int]],
                   symbols: list[str], max_float: int) -> int:
    sym0, sym1 = symbols
    normalized = "\n".join("".join(sym1 if cell else sym0 for cell in row) for row in grid)
    cur = conn.execute(
        "INSERT INTO patterns (grid_text, width, height, symbols, max_float, version, created_at)"
        " VALUES (?, ?, ?, ?, ?, 1, ?)",
        (normalized, len(grid[0]), len(grid), json.dumps(symbols), max_float, _now()),
    )
    conn.commit()
    return cur.lastrowid


def list_patterns(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT p.id, p.grid_text, p.width, p.height, p.symbols, p.max_float,"
        " p.version, p.created_at,"
        " (SELECT COUNT(*) FROM records r WHERE r.pattern_id=p.id) AS woven_rows,"
        " (SELECT MAX(r.row_index) FROM records r WHERE r.pattern_id=p.id) AS last_row,"
        " (SELECT s.version FROM solutions s WHERE s.pattern_id=p.id) AS solution_version"
        " FROM patterns p ORDER BY p.id DESC"
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["symbols"] = json.loads(d["symbols"])
        # 只有与当前图样版本一致的方案才是有效指引
        d["has_solution"] = d.get("solution_version") == d["version"]
        out.append(d)
    return out


def get_pattern(conn: sqlite3.Connection, pid: int) -> dict | None:
    row = conn.execute("SELECT * FROM patterns WHERE id=?", (pid,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    d["symbols"] = json.loads(d["symbols"])
    return d


def update_max_float(conn: sqlite3.Connection, pid: int, max_float: int) -> int:
    conn.execute("UPDATE patterns SET max_float=?, version=version+1 WHERE id=?",
                 (max_float, pid))
    conn.commit()
    return get_pattern(conn, pid)["version"]


def bump_version(conn: sqlite3.Connection, pid: int) -> int:
    conn.execute("UPDATE patterns SET version=version+1 WHERE id=?", (pid,))
    conn.commit()
    return get_pattern(conn, pid)["version"]


def bump_solve_seq(conn: sqlite3.Connection, pid: int) -> int:
    """登记一次新的求解提交，返回该图样的新求解序号。"""
    conn.execute("UPDATE patterns SET solve_seq=solve_seq+1 WHERE id=?", (pid,))
    conn.commit()
    return get_pattern(conn, pid)["solve_seq"]


def get_records(conn: sqlite3.Connection, pid: int) -> dict[int, int]:
    rows = conn.execute(
        "SELECT row_index, mask FROM records WHERE pattern_id=? ORDER BY row_index", (pid,)
    ).fetchall()
    return {r["row_index"]: r["mask"] for r in rows}


def upsert_record(conn: sqlite3.Connection, pid: int, row_index: int, mask: int) -> None:
    conn.execute(
        "INSERT INTO records (pattern_id, row_index, mask, updated_at) VALUES (?, ?, ?, ?)"
        " ON CONFLICT(pattern_id, row_index) DO UPDATE SET mask=excluded.mask, updated_at=excluded.updated_at",
        (pid, row_index, mask, _now()),
    )
    conn.execute("UPDATE patterns SET version=version+1 WHERE id=?", (pid,))
    conn.commit()


def delete_record(conn: sqlite3.Connection, pid: int, row_index: int) -> None:
    conn.execute("DELETE FROM records WHERE pattern_id=? AND row_index=?", (pid, row_index))
    conn.execute("UPDATE patterns SET version=version+1 WHERE id=?", (pid,))
    conn.commit()


def count_woven(conn: sqlite3.Connection, pid: int) -> int:
    """有实录（mask<>0）的行数。"""
    return conn.execute(
        "SELECT COUNT(*) AS c FROM records WHERE pattern_id=? AND mask<>0", (pid,)
    ).fetchone()["c"]


def save_solution(conn: sqlite3.Connection, pid: int, version: int, payload: dict,
                  commit: bool = True) -> None:
    conn.execute(
        "INSERT INTO solutions (pattern_id, version, payload, updated_at) VALUES (?, ?, ?, ?)"
        " ON CONFLICT(pattern_id) DO UPDATE SET version=excluded.version,"
        " payload=excluded.payload, updated_at=excluded.updated_at",
        (pid, version, json.dumps(payload, ensure_ascii=False), _now()),
    )
    if commit:
        conn.commit()


def get_solution(conn: sqlite3.Connection, pid: int) -> dict | None:
    row = conn.execute(
        "SELECT version, payload FROM solutions WHERE pattern_id=?", (pid,)
    ).fetchone()
    if row is None:
        return None
    return {"version": row["version"], "payload": json.loads(row["payload"])}
