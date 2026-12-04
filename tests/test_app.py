"""Flask API 集成测试：录入、求解、报拆、陈旧结果丢弃、持久化。"""

import os
import tempfile
import time

import pytest

_tmp = tempfile.mkdtemp(prefix="jacquard-test-")
os.environ["JACQUARD_DB"] = os.path.join(_tmp, "test.db")
os.environ["SOLVE_DELAY"] = "1.0"  # 便于制造“求解期间交错报拆”

from app import create_app  # noqa: E402
from app.solver import parse_grid  # noqa: E402


@pytest.fixture()
def client():
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def create(client, text, limit=2):
    resp = client.post("/api/patterns", json={"grid_text": text, "max_float": limit})
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()


def wait_job(client, job_id, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").get_json()
        if job["status"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError("任务超时未完成")


def test_create_validation_errors(client):
    r = client.post("/api/patterns", json={"grid_text": "AAA\nAAA", "max_float": 2})
    assert r.status_code == 400 and "两种符号" in r.get_json()["error"]
    r = client.post("/api/patterns", json={"grid_text": "AB\nABA", "max_float": 2})
    assert r.status_code == 400 and "等宽" in r.get_json()["error"]
    r = client.post("/api/patterns", json={"grid_text": "AB", "max_float": 0})
    assert r.status_code == 400


def test_record_legal_and_boundary_rejected(client):
    st = create(client, "AAABBB\nAAABBB", 2)
    pid = st["id"]
    # 行 0 合法段内缝
    r = client.post(f"/api/patterns/{pid}/rows/0/record", json={"gaps": [2]})
    assert r.status_code == 200
    assert r.get_json()["rows"][0]["woven"] is True
    # 段边界缝 3 被拒绝（不落库）
    r = client.post(f"/api/patterns/{pid}/rows/1/record", json={"gaps": [3]})
    assert r.status_code == 400 and "边界" in r.get_json()["error"]
    # 浮线超限的实织允许如实录入（由求解器判定拆除），不拒绝
    r = client.post(f"/api/patterns/{pid}/rows/1/record", json={"gaps": [2]})
    assert r.status_code == 200
    assert r.get_json()["rows"][1]["recorded_gaps"] == [2]
    # 越界行号
    r = client.post(f"/api/patterns/{pid}/rows/9/record", json={"gaps": []})
    assert r.status_code == 400


def test_record_must_be_continuous(client):
    st = create(client, "AAABBB\nAAABBB\nAAABBB", 2)
    pid = st["id"]
    # 跳过第 0 行直接录第 1 行 -> 拒绝
    r = client.post(f"/api/patterns/{pid}/rows/1/record", json={"gaps": [2]})
    assert r.status_code == 400 and "连续" in r.get_json()["error"]
    # 依次录 0、1 行
    assert client.post(f"/api/patterns/{pid}/rows/0/record",
                       json={"gaps": [2]}).status_code == 200
    assert client.post(f"/api/patterns/{pid}/rows/1/record",
                       json={"gaps": [1]}).status_code == 200
    # 重录已存在的行允许（修正实录，缝 1、2 均为 A 段内合法缝）
    assert client.post(f"/api/patterns/{pid}/rows/0/record",
                       json={"gaps": [1]}).status_code == 200
    # 报拆末行后，下一条只能录回该行
    client.post(f"/api/patterns/{pid}/unravel")
    r = client.post(f"/api/patterns/{pid}/rows/2/record", json={"gaps": [2]})
    assert r.status_code == 400 and "连续" in r.get_json()["error"]
    assert client.post(f"/api/patterns/{pid}/rows/1/record",
                       json={"gaps": [2]}).status_code == 200


def test_full_rework_flow_and_persistence(client):
    st = create(client, "AAAAB\nAAAAB", 2)
    pid = st["id"]
    # 两行都录同一合法掩码 {1,3}，相邻冲突
    for r in (0, 1):
        resp = client.post(f"/api/patterns/{pid}/rows/{r}/record", json={"gaps": [1, 3]})
        assert resp.status_code == 200
    st = client.get(f"/api/patterns/{pid}").get_json()
    assert st["woven_count"] == 2
    assert st["version"] == 3  # 新建 v1，两次录入各 +1

    job = client.post(f"/api/patterns/{pid}/solve").get_json()
    result = wait_job(client, job["job_id"])
    assert result["status"] == "done"
    st = client.get(f"/api/patterns/{pid}").get_json()
    sol = st["solution"]["payload"]
    assert sol["solvable"] is True
    assert sol["retained"] == 1
    assert sol["rows_to_rip"] == [1]
    assert not (sol["masks"][0] & sol["masks"][1])
    assert st["solution"]["version"] == st["version"]

    # 报拆末行：实录被移除、版本递增、旧方案被清空、剩余已织行立即变化
    r = client.post(f"/api/patterns/{pid}/unravel")
    assert r.status_code == 200
    body = r.get_json()
    assert body["unraveled_row"] == 1
    assert body["woven_count"] == 1
    assert body["version"] == 4
    assert body["solution"] is None

    # 再次求解：只剩 1 行实录，应可保留，无需拆行
    job = client.post(f"/api/patterns/{pid}/solve").get_json()
    wait_job(client, job["job_id"])
    st = client.get(f"/api/patterns/{pid}").get_json()
    sol = st["solution"]["payload"]
    assert sol["retained"] == 1
    assert sol["rows_to_rip"] == []

    # 继续报拆到空，再报拆应 409
    client.post(f"/api/patterns/{pid}/unravel")
    r = client.post(f"/api/patterns/{pid}/unravel")
    assert r.status_code == 409


def test_stale_solve_result_discarded_on_interleaved_unravel(client):
    st = create(client, "AAAAB\nAAAAB\nAAAAB", 2)
    pid = st["id"]
    for r in range(3):
        client.post(f"/api/patterns/{pid}/rows/{r}/record", json={"gaps": [1, 3]})
    version_before = client.get(f"/api/patterns/{pid}").get_json()["version"]

    # 提交求解（后台延时 1 秒），求解期间立即报拆一行
    job = client.post(f"/api/patterns/{pid}/solve").get_json()
    assert job["state"]["version"] == version_before
    r = client.post(f"/api/patterns/{pid}/unravel")
    assert r.get_json()["version"] == version_before + 1

    result = wait_job(client, job["job_id"])
    # 迟到的旧版本结果：标记 stale，且不得写入方案
    assert result["status"] == "stale"
    assert result["version"] == version_before
    st = client.get(f"/api/patterns/{pid}").get_json()
    assert st["solution"] is None
    assert st["woven_count"] == 2

    # 重新求解（无交错）后方案正常落库，且基于最新实录
    job2 = client.post(f"/api/patterns/{pid}/solve").get_json()
    wait_job(client, job2["job_id"])
    st = client.get(f"/api/patterns/{pid}").get_json()
    assert st["solution"] is not None
    assert st["solution"]["version"] == st["version"]
    assert st["solution"]["payload"]["rows_to_rip"] == [1]


def test_unsolvable_pattern_keeps_records(client):
    # L=1 两行长段，每行唯一掩码相同且必冲突 -> 从头织也无解
    st = create(client, "AAAB\nAAAB", 1)
    pid = st["id"]
    client.post(f"/api/patterns/{pid}/rows/0/record", json={"gaps": [1, 2]})
    client.post(f"/api/patterns/{pid}/rows/1/record", json={"gaps": [1, 2]})
    job = client.post(f"/api/patterns/{pid}/solve").get_json()
    wait_job(client, job["job_id"])
    st = client.get(f"/api/patterns/{pid}").get_json()
    sol = st["solution"]["payload"]
    assert sol["solvable"] is False
    assert st["woven_count"] == 2  # 实录保留


def test_limit_change_invalidates_solution(client):
    st = create(client, "AAAAB\nAAAAB", 2)
    pid = st["id"]
    client.post(f"/api/patterns/{pid}/rows/0/record", json={"gaps": [1, 3]})
    job = client.post(f"/api/patterns/{pid}/solve").get_json()
    wait_job(client, job["job_id"])
    assert client.get(f"/api/patterns/{pid}").get_json()["solution"] is not None
    r = client.patch(f"/api/patterns/{pid}/limit", json={"max_float": 3})
    assert r.status_code == 200
    st = r.get_json()
    assert st["max_float"] == 3 and st["solution"] is None
    # 旧 L 下的非法浮线现在可被接受
    r2 = client.post(f"/api/patterns/{pid}/rows/1/record", json={"gaps": [2]})
    assert r2.status_code == 200


def test_patterns_list_and_404(client):
    create(client, "AABB\nBBAA", 2)
    data = client.get("/api/patterns").get_json()
    assert len(data["patterns"]) >= 1
    assert client.get("/api/patterns/99999").status_code == 404
    assert client.post("/api/patterns/99999/solve").status_code == 404


def test_grid_parse_matches_stored(client):
    text = "AB AB\nBA BA"
    st = create(client, text, 2)
    assert st["grid"] == parse_grid(text)
    assert st["symbols"] == ["A", "B"]
    assert st["width"] == 4 and st["height"] == 2


def test_two_patterns_solve_independently_with_same_version(client):
    """两幅图交错求解：各自有独立任务和方案，即使版本号相同也不串用。"""
    left = create(client, "AAAAB\nAAAAB", 2)
    right = create(client, "AAAAB\nAAAAB", 2)   # 同一图样、同一版本 v1
    assert left["version"] == right["version"] == 1

    job_l = client.post(f"/api/patterns/{left['id']}/solve").get_json()
    job_r = client.post(f"/api/patterns/{right['id']}/solve").get_json()
    assert job_l["job_id"] != job_r["job_id"]
    assert job_l["job"]["pattern_id"] == left["id"]
    assert job_r["job"]["pattern_id"] == right["id"]

    res_l = wait_job(client, job_l["job_id"])
    res_r = wait_job(client, job_r["job_id"])
    assert res_l["status"] == "done" and res_r["status"] == "done"

    st_l = client.get(f"/api/patterns/{left['id']}").get_json()
    st_r = client.get(f"/api/patterns/{right['id']}").get_json()
    assert st_l["solution"] is not None and st_r["solution"] is not None
    assert st_l["solution"]["version"] == st_l["version"]
    assert st_r["solution"]["version"] == st_r["version"]
    # 两幅图版本相同，但方案各自落库，互不覆盖
    assert st_l["solution"]["payload"] == st_r["solution"]["payload"]
    assert st_l["solution"]["version"] == st_r["solution"]["version"] == 1


def test_resume_solve_status_for_pattern(client):
    """换回原图时可续查该图样的最近任务；已算好则方案直接可用。"""
    st = create(client, "AAAAB\nAAAAB", 2)
    pid = st["id"]
    client.post(f"/api/patterns/{pid}/rows/0/record", json={"gaps": [1, 3]})
    job = client.post(f"/api/patterns/{pid}/solve").get_json()

    status = client.get(f"/api/patterns/{pid}/solve-status").get_json()
    assert status["pattern_id"] == pid
    assert status["job"]["id"] == job["job_id"]
    assert status["job"]["status"] == "running"

    wait_job(client, job["job_id"])
    status = client.get(f"/api/patterns/{pid}/solve-status").get_json()
    assert status["job"]["status"] == "done"
    assert status["state"]["solution"]["version"] == status["state"]["version"]
    assert status["state"]["id"] == pid

    # 另一幅图没有任务，也不应看到上一幅的任务
    other = create(client, "ABBA\nBBAA", 2)["id"]
    other_status = client.get(f"/api/patterns/{other}/solve-status").get_json()
    assert other_status["job"] is None


def test_new_solve_supersedes_running_job(client):
    """同一幅图重复求解：旧任务算完只标记 superseded，不落库、不覆盖新方案。"""
    st = create(client, "AAAAB\nAAAAB", 2)
    pid = st["id"]
    client.post(f"/api/patterns/{pid}/rows/0/record", json={"gaps": [1, 3]})
    first = client.post(f"/api/patterns/{pid}/solve").get_json()
    second = client.post(f"/api/patterns/{pid}/solve").get_json()

    r1 = wait_job(client, first["job_id"])
    r2 = wait_job(client, second["job_id"])
    assert r1["status"] == "superseded"
    assert r2["status"] == "done"
    st = client.get(f"/api/patterns/{pid}").get_json()
    assert st["solution"] is not None
    assert st["solution"]["version"] == st["version"]


def test_late_stale_result_does_not_overwrite_newer_solution(client):
    """旧任务迟到不得覆盖后来的新方案。"""
    st = create(client, "AAAAB\nAAAAB", 2)
    pid = st["id"]
    client.post(f"/api/patterns/{pid}/rows/0/record", json={"gaps": [1, 3]})
    slow = client.post(f"/api/patterns/{pid}/solve").get_json()
    # 求解期间改 L：旧任务必 stale；再求解得到新方案
    client.patch(f"/api/patterns/{pid}/limit", json={"max_float": 3})
    fresh = client.post(f"/api/patterns/{pid}/solve").get_json()
    r_fresh = wait_job(client, fresh["job_id"])
    assert r_fresh["status"] == "done"
    st_after_fresh = client.get(f"/api/patterns/{pid}").get_json()
    assert st_after_fresh["solution"]["payload"]["solvable"] is True

    r_slow = wait_job(client, slow["job_id"])
    assert r_slow["status"] == "stale"
    st_final = client.get(f"/api/patterns/{pid}").get_json()
    assert st_final["version"] == st_after_fresh["version"]
    assert st_final["solution"] == st_after_fresh["solution"]


def test_list_exposes_job_and_solution_status(client):
    """历史列表带 has_solution / job_status，供前端展示与续查。"""
    st = create(client, "ABBA\nBBAA", 2)
    pid = st["id"]
    job = client.post(f"/api/patterns/{pid}/solve").get_json()
    lst = client.get("/api/patterns").get_json()["patterns"]
    row = next(p for p in lst if p["id"] == pid)
    assert row["has_solution"] is False
    assert row["job_status"] == "running"
    wait_job(client, job["job_id"])
    row = next(p for p in client.get("/api/patterns").get_json()["patterns"]
               if p["id"] == pid)
    assert row["has_solution"] is True
    assert row["job_status"] == "done"

