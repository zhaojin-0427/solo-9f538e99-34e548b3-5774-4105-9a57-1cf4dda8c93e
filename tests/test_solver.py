"""求解器单元测试：含与暴力枚举的对照测试。"""

import itertools

import pytest

from app.solver import (
    GridError,
    feasible_masks,
    gaps_from_mask,
    legal_tuck_gaps,
    mask_from_gaps,
    parse_grid,
    row_segments,
    solve,
)


def brute_force(grid, limit, recorded, woven=None):
    """暴力枚举所有行掩码。

    返回 None 表示图样本身无解；否则返回 (retained, suffix_count)，
    其中实录前缀一行都保不住时 retained=0、suffix 为全局最少藏线。
    """
    n, w = len(grid), len(grid[0])
    if woven is None:
        woven = [m != 0 for m in recorded]
    size = 1 << max(w - 1, 0)
    feas = [feasible_masks(row, limit) for row in grid]
    if any(not f for f in feas):
        return None
    any_combo = False
    best_prefix = None   # (k, -suffix)
    best_global = None   # 最小全局藏线数
    for combo in itertools.product(range(size), repeat=n):
        if any(m not in feas[r] for r, m in enumerate(combo)):
            continue
        if any(combo[r] & combo[r - 1] for r in range(1, n)):
            continue
        any_combo = True
        total_tucks = sum(m.bit_count() for m in combo)
        if best_global is None or total_tucks < best_global:
            best_global = total_tucks
        # 该组合与实录前缀的连续匹配长度 k（遇未织行、失配或相邻冲突即停）
        k = 0
        prev = 0
        for r in range(n):
            if not woven[r]:
                break
            if combo[r] != recorded[r]:
                break
            if r > 0 and (recorded[r] & prev):
                break
            prev = recorded[r]
            k = r + 1
        suffix = sum(combo[r].bit_count() for r in range(k, n))
        cand = (k, -suffix)
        if best_prefix is None or cand > best_prefix:
            best_prefix = (k, suffix)
    if not any_combo:
        return None
    return best_prefix if best_prefix is not None else (0, best_global)


def test_parse_grid_basic():
    grid = parse_grid("AB\nBA")
    assert grid == [[0, 1], [1, 0]]
    assert len(grid) == 2


def test_parse_grid_spaces_and_symbols():
    grid = parse_grid("█ □\n□ █\n")
    assert grid == [[0, 1], [1, 0]]


def test_parse_grid_rejects_ragged():
    with pytest.raises(GridError):
        parse_grid("ABA\nAB")


def test_parse_grid_rejects_wrong_symbol_count():
    with pytest.raises(GridError):
        parse_grid("AAA\nAAA")
    with pytest.raises(GridError):
        parse_grid("ABC\nCBA")


def test_parse_grid_limits():
    with pytest.raises(GridError):
        parse_grid("\n".join("AB" for _ in range(25)))
    with pytest.raises(GridError):
        parse_grid("ABABABABABABABABA")  # 17 针


def test_row_segments_and_legal_gaps():
    row = [0, 0, 1, 1, 1, 0]
    assert row_segments(row) == [(0, 1), (2, 4), (5, 5)]
    assert legal_tuck_gaps(row) == [1, 3, 4]  # 缝 2、5 是段边界，缝 6 在针幅外


def test_segment_feasibility():
    # 整行同色 6 针：L=1 必须在缝 1..5 全藏；L=6 可以不藏
    row = [0] * 6
    f1 = feasible_masks(row, 1)
    assert mask_from_gaps([1, 2, 3, 4, 5], 6) in f1
    assert 0 not in f1
    f6 = feasible_masks(row, 6)
    assert 0 in f6
    # L=2：天然固线位置 0、6，间距 6 > 2，空掩码不合法；掩码 2,4 合法（位置 0,2,4,6）
    f2 = feasible_masks(row, 2)
    assert mask_from_gaps([2, 4], 6) in f2
    assert mask_from_gaps([3], 6) not in f2  # 0..3=3 > 2


def test_width_one():
    grid = parse_grid("A\nB\nA")
    res = solve(grid, 1, [0, 0, 0], [False, False, False])
    assert res["solvable"]
    assert res["masks"] == [0, 0, 0]
    assert res["retained"] == 0
    assert res["suffix_tuck_count"] == 0


def test_alternating_rows_no_conflict_possible():
    grid = parse_grid("ABABAB\nBABABA")
    res = solve(grid, 1)
    assert res["solvable"]
    # 两行均为单针段，没有段内缝，掩码都为 0，天然无冲突
    assert res["masks"] == [0, 0]


def test_solid_rows_l1_unsolvable():
    # 两行长色段（A 占 5 针），L=1 时每行都必须在缝 2,3,4,5 藏线 -> 同缝冲突，
    # 从头织也无解；L=2 时有解
    grid = parse_grid("AAAAB\nAAAAB")
    res = solve(grid, 1)
    assert res["solvable"] is False
    res2 = solve(grid, 2)
    assert res2["solvable"]


def test_prefix_conflict_forces_rip_one():
    # L=2：两行长色段 5 针，实录两行用同一合法掩码 {1,3}（位置 0,1,3,5），
    # 相邻行同缝冲突 -> 必须拆 1 行；拆后存在不相交的可行掩码 {2,4}，故整体有解
    grid = parse_grid("AAAAB\nAAAAB")
    m = mask_from_gaps([1, 3], 5)
    res = solve(grid, 2, [m, m], [True, True])
    assert res["solvable"]
    assert res["retained"] == 1
    assert res["rows_to_rip"] == [1]
    assert not (res["masks"][0] & res["masks"][1])
    assert res["prefix_fail_row"] == 1


def test_backtrack_past_failed_prefix():
    # 三行长色段 4 针 L=1：唯一可行掩码 {2,3,4}，任意相邻行都冲突
    # 实录三行 -> 保留 k=1（第 0 行），拆 1、2 行后补织仍冲突，
    # 因此 k 回退到 0，从头安排也无解 -> solvable False
    grid = parse_grid("AAAB\nAAAB\nAAAB")
    m = mask_from_gaps([1, 2, 3], 4)
    res = solve(grid, 1, [m, m, m], [True, True, True])
    assert res["solvable"] is False


def test_min_suffix_tucks_prefers_fewer_tucks():
    # L=6：任意行都可以 0 藏线 -> 补织 0 处
    grid = parse_grid("AAAAAB\nBAAAAA")
    res = solve(grid, 6, [0, 0], [False, False])
    assert res["suffix_tuck_count"] == 0


def test_invalid_recorded_boundary_tuck():
    grid = parse_grid("AAABBB\nAAABBB")
    # 缝 3 是段边界，录入会被求解判定前缀失败
    bad = mask_from_gaps([3], 6)
    res = solve(grid, 2, [bad, 0], [True, False])
    assert res["solvable"]
    assert res["retained"] == 0
    assert res["rows_to_rip"] == [0]
    assert "边界" in res["prefix_fail_reason"]


def test_recorded_float_exceeded():
    grid = parse_grid("AAAAAB")
    # 未织行 mask=0：不计入前缀，直接求解补织方案
    res = solve(grid, 2, [0], [False])
    assert res["solvable"]
    assert res["retained"] == 0
    assert res["rows_to_rip"] == []
    # 已织但零藏线、且浮线超限：该行必须拆
    res2 = solve(grid, 2, [0], [True])
    assert res2["retained"] == 0
    assert res2["rows_to_rip"] == [0]
    res3 = solve(grid, 2, [mask_from_gaps([3], 6)], [True])  # 3..6=3>2
    assert res3["retained"] == 0
    assert res3["rows_to_rip"] == [0]


@pytest.mark.parametrize("seed_grid,limit,recorded_gaps", [
    (["AABBAB", "BBAAAB", "ABBBAA"], 2, [[2], [], [4]]),
    (["AABB", "AABB", "ABAB", "BBAB"], 2, [[2], [], [], [2]]),
    (["ABAB", "ABAB", "AAAB"], 1, [[], [], [1, 2, 3]]),
    (["AAAAAB", "AABBAB", "BBBBAB"], 3, [[2, 4], [3], []]),
])
def test_matches_brute_force(seed_grid, limit, recorded_gaps):
    grid = parse_grid("\n".join(seed_grid))
    w = len(grid[0])
    recorded = [mask_from_gaps(g, w) for g in recorded_gaps]
    woven = [True] * len(recorded)
    res = solve(grid, limit, recorded, woven)
    bf = brute_force(grid, limit, recorded, woven)
    if bf is None:
        assert res["solvable"] is False
        return
    assert res["solvable"]
    assert (res["retained"], res["suffix_tuck_count"]) == bf
    # 校验返回掩码确实满足全部约束
    for r, m in enumerate(res["masks"]):
        assert m in feasible_masks(grid[r], limit)
        if r < res["retained"]:
            assert m == recorded[r]
        if r > 0:
            assert not (m & res["masks"][r - 1])
    # tuck_gaps 与 masks 一致
    for r, m in enumerate(res["masks"]):
        assert gaps_from_mask(m, w) == res["tuck_gaps"][r]


def test_max_size_brute_force_small():
    grid = parse_grid("AABB\nABAB\nBBAA\nABBA")
    recorded = [0, 0, 0, 0]
    woven = [False] * 4
    res = solve(grid, 2, recorded, woven)
    bf = brute_force(grid, 2, recorded, woven)
    assert (res["retained"], res["suffix_tuck_count"]) == bf


def test_randomized_against_brute_force():
    import random
    rng = random.Random(20261204)
    for _ in range(80):
        w = rng.randint(2, 6)
        n = rng.randint(1, 4)
        # 保证每行都含两个符号
        rows = []
        for _ in range(n):
            while True:
                row = [rng.randint(0, 1) for _ in range(w)]
                if len(set(row)) == 2:
                    break
            rows.append("".join("B" if c else "A" for c in row))
        grid = parse_grid("\n".join(rows))
        limit = rng.randint(1, w)
        woven = [rng.random() < 0.7 for _ in range(n)]
        recorded = []
        for r, is_woven in enumerate(woven):
            if not is_woven:
                recorded.append(0)
                continue
            legal = legal_tuck_gaps(grid[r])
            gaps = [g for g in legal if rng.random() < 0.5]
            recorded.append(mask_from_gaps(gaps, w))
        res = solve(grid, limit, recorded, woven)
        bf = brute_force(grid, limit, recorded, woven)
        if bf is None:
            assert res["solvable"] is False
            continue
        assert res["solvable"]
        assert (res["retained"], res["suffix_tuck_count"]) == bf
        # 约束完整性检查
        for r, m in enumerate(res["masks"]):
            assert m in feasible_masks(grid[r], limit)
            if r > 0:
                assert not (m & res["masks"][r - 1])
            if r < res["retained"]:
                assert m == recorded[r]
        # 保留行数确实是最大可行前缀
        assert res["retained"] <= sum(woven)
