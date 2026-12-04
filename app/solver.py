"""双色提花返工求解器。

建模约定
========
- 方格图每行 W 针，针位按从左到右 0..W-1 编号。
- 针缝（两根相邻针之间的缝）按 1..W-1 编号：针缝 g 位于针 g-1 与针 g 之间。
- 每行连续同色针组成若干色段 [a, b]（闭区间，针位编号）。
- 色段两端边界是天然固线点：左边界对应缝 a（a=0 时为布边），
  右边界对应缝 b+1（b+1=W 时为布边）。
- 段内藏线点只能落在段内缝 a+1..b 上（边界缝由相邻异色段共享，属天然固线，
  不能也无需再藏线）。
- 把缝编号 g 看作“固线位置 g”（布边位置为 0 与 W），相邻固线位置
  p<q 之间浮线跨针数为 q-p，必须 <= 浮线上限 L。
- 每行藏线方案用位掩码表示：缝 g 藏线则置位 bit g-1。
- 相邻两行不得在同一缝藏线：相邻行掩码按位与必须为 0。

优化目标（字典序）
==================
1. 尽量多保留从首行起的连续已织行；
2. 在此基础上，使补织各行（含被拆的实录行与尚未织的行）藏线总数最少。

实现上对全部行做一次自底向上的子集（SOS）动态规划，
best[r][m] = 第 r 行使用掩码 m 时，r..末行所需的最少藏线数。
天然支持“前缀保留失败后继续向前拆行”的回溯，无需重复求解。
"""

from __future__ import annotations

MAX_ROWS = 24
MAX_COLS = 16


class GridError(ValueError):
    """图样输入不合法。"""


class SolveError(ValueError):
    """求解输入不合法。"""


def parse_grid(text: str) -> list[list[int]]:
    """解析等宽双色方格图。

    接受任意两个不同的非空白字符作为两色符号（如 AB、01、█□）。
    允许行间空白与行内空格（制表/空格会被去除）。
    返回 0/1 矩阵；两个符号的映射由 :func:`grid_symbols` 给出。
    """
    if text is None or not str(text).strip():
        raise GridError("图样为空")
    lines = []
    for raw in str(text).splitlines():
        line = "".join(raw.split())
        if line:
            lines.append(line)
    if not lines:
        raise GridError("图样为空")
    if len(lines) > MAX_ROWS:
        raise GridError(f"最多 {MAX_ROWS} 行，当前 {len(lines)} 行")
    width = len(lines[0])
    if width > MAX_COLS:
        raise GridError(f"最多 {MAX_COLS} 针，当前 {width} 针")
    if width == 0:
        raise GridError("图样为空行")
    for i, line in enumerate(lines):
        if len(line) != width:
            raise GridError(f"第 {i + 1} 行宽度 {len(line)} 与首行 {width} 不一致，需等宽")
    symbols = sorted(set("".join(lines)))
    if len(symbols) != 2:
        raise GridError(f"必须恰好包含两种符号，当前发现 {len(symbols)} 种：{''.join(symbols)}")
    mapping = {symbols[0]: 0, symbols[1]: 1}
    return [[mapping[ch] for ch in line] for line in lines]


def grid_symbols(text: str) -> list[str]:
    """返回图样中两个颜色符号（按排序顺序，对应 0/1）。"""
    lines = ["".join(raw.split()) for raw in str(text).splitlines()]
    symbols = sorted(set("".join(line for line in lines if line)))
    if len(symbols) != 2:
        raise GridError("必须恰好包含两种符号")
    return symbols


def row_segments(row: list[int]) -> list[tuple[int, int]]:
    """返回一行的连续同色段 [(a, b), ...]，针位闭区间。"""
    segs: list[tuple[int, int]] = []
    start = 0
    for i in range(1, len(row)):
        if row[i] != row[i - 1]:
            segs.append((start, i - 1))
            start = i
    segs.append((start, len(row) - 1))
    return segs


def legal_tuck_gaps(row: list[int]) -> list[int]:
    """该行允许藏线的缝编号（段内缝，1..W-1）。"""
    return [g for g in range(1, len(row)) if row[g - 1] == row[g]]


def _segment_choices(a: int, b: int, limit: int) -> list[int]:
    """单个色段 [a,b] 内所有满足浮线限制的藏线掩码片段。"""
    interior = list(range(a + 1, b + 1))  # 段内缝编号
    left, right = a, b + 1                # 两端天然固线位置
    out: list[int] = []

    def rec(k: int, last: int, mask: int) -> None:
        if k == len(interior):
            if right - last <= limit:
                out.append(mask)
            return
        gap = interior[k]
        # 不在此缝藏线
        rec(k + 1, last, mask)
        # 在此缝藏线（与上一固线点距离不得超限）
        if gap - last <= limit:
            rec(k + 1, gap, mask | (1 << (gap - 1)))

    rec(0, left, 0)
    return out


def feasible_masks(row: list[int], limit: int) -> frozenset[int]:
    """该行所有满足段内浮线限制的藏线掩码。"""
    width = len(row)
    if width == 1:
        return frozenset({0})
    choices = [_segment_choices(a, b, limit) for a, b in row_segments(row)]
    results: list[int] = [0]
    for piece in choices:
        results = [m | p for m in results for p in piece]
    return frozenset(results)


def gaps_from_mask(mask: int, width: int) -> list[int]:
    """掩码 -> 藏线缝编号列表（1..W-1，升序）。"""
    return [g for g in range(1, width) if mask & (1 << (g - 1))]


def mask_from_gaps(gaps: list[int], width: int) -> int:
    """藏线缝编号列表 -> 掩码，并校验缝编号范围。"""
    mask = 0
    for g in gaps:
        if not isinstance(g, int) or g < 1 or g > width - 1:
            raise SolveError(f"针缝编号 {g} 超出范围 1..{max(width - 1, 0) if width > 1 else 0}")
        mask |= 1 << (g - 1)
    return mask


def _validate_recorded(mask: int, legal: int, feas: frozenset[int]) -> str | None:
    """校验实录掩码，返回错误原因；合法返回 None。"""
    if mask & ~legal:
        return "藏线落在色段边界缝（天然固线点）或针幅之外"
    if mask not in feas:
        return "相邻固线点间距超过浮线上限"
    return None


def solve(
    grid: list[list[int]],
    limit: int,
    recorded_masks: list[int] | None = None,
    woven: list[bool] | None = None,
) -> dict:
    """求解返工方案。

    参数
    ----
    grid: :func:`parse_grid` 得到的 0/1 矩阵（n 行，每行 W 针）。
    limit: 浮线最长跨针数 L（正整数）。
    recorded_masks: 每行实织藏线掩码，长度 n；未织行给 0。
    woven: 每行是否已实织（允许“已织但零藏线”，此时掩码为 0 仍需参与前缀校验）。
           为 None 时退化为“掩码非 0 即已织”。

    返回
    ----
    dict，字段：
      solvable            图样本身是否有解（从头织也无解时为 False）
      retained            可保留的连续首行行数
      masks               建议的每行藏线掩码（保留行等于实录）
      tuck_gaps           建议的每行藏线缝编号列表
      suffix_tuck_count   补织各行藏线总数
      total_tuck_count    全部行藏线总数（含保留的实录）
      rows_to_rip         需拆除的实录行号（0 基）
      prefix_fail_row     首个无法保留的行号（无则 None）及原因
      recorded_tuck_count 实录藏线总数
    """
    if not grid:
        raise SolveError("图样为空")
    if not isinstance(limit, int) or limit < 1:
        raise SolveError("浮线最长跨针数必须为正整数")
    n = len(grid)
    width = len(grid[0])
    if recorded_masks is None:
        recorded_masks = [0] * n
    if len(recorded_masks) != n:
        raise SolveError("实录行数与图样行数不一致")
    if woven is None:
        woven = [m != 0 for m in recorded_masks]
    if len(woven) != n:
        raise SolveError("woven 标志行数与图样行数不一致")

    feas = [feasible_masks(row, limit) for row in grid]
    legal_masks = [
        sum(1 << (g - 1) for g in legal_tuck_gaps(row)) for row in grid
    ]

    size = 1 << max(width - 1, 0)
    full = size - 1
    inf = n * width + 1

    # ---------- 自底向上 SOS 动态规划 ----------
    # best[r][m]：第 r 行取掩码 m 时，r..n-1 行的最少藏线数
    best: list[list[int]] = [[] for _ in range(n)]
    parent: list[list[int]] = [[] for _ in range(n)]
    base = [m.bit_count() if m in feas[n - 1] else inf for m in range(size)]
    best[n - 1] = base
    for r in range(n - 2, -1, -1):
        nxt = best[r + 1]
        sub = nxt[:]                       # sub[v] = min_{s ⊆ v} nxt[s]
        arg = list(range(size))            # 取得 sub[v] 的掩码 s
        for bit in range(width - 1):
            step = 1 << bit
            for v in range(size):
                if v & step:
                    u = v ^ step
                    if sub[u] < sub[v]:
                        sub[v] = sub[u]
                        arg[v] = arg[u]
        cur = [inf] * size
        par = [-1] * size
        for m in range(size):
            if m in feas[r]:
                v = full ^ m               # 下一行掩码必须是 ~m 的子集
                if sub[v] < inf:
                    cur[m] = m.bit_count() + sub[v]
                    par[m] = arg[v]
        best[r] = cur
        parent[r] = par

    from_scratch = min(best[0])
    if from_scratch >= inf:
        return {
            "solvable": False,
            "retained": 0,
            "masks": [0] * n,
            "tuck_gaps": [[] for _ in range(n)],
            "suffix_tuck_count": 0,
            "total_tuck_count": 0,
            "rows_to_rip": [r for r in range(n) if woven[r]],
            "prefix_fail_row": None,
            "prefix_fail_reason": "该图样在当前浮线限制下从头织也无解（相邻行藏线缝冲突无法避免）",
            "recorded_tuck_count": sum(m.bit_count() for m in recorded_masks),
        }

    # ---------- 校验从首行起的连续实录前缀 ----------
    prev = 0
    stop = 0
    fail_row = None
    fail_reason = None
    for r in range(n):
        if not woven[r]:
            stop = r
            break  # 到达尚未实织的行
        m = recorded_masks[r]
        err = _validate_recorded(m, legal_masks[r], feas[r])
        if err is not None:
            stop, fail_row, fail_reason = r, r, err
            break
        if r > 0 and (m & prev):
            stop, fail_row, fail_reason = r, r, "与上一行在同一针缝藏线"
            break
        prev = m
    else:
        stop = n

    # ---------- 选择可保留的最大前缀 k，并回溯补织方案 ----------
    chosen_k = 0
    start_mask = -1
    for k in range(stop, -1, -1):
        if k == n:
            chosen_k, start_mask = n, -1
            break
        prev = recorded_masks[k - 1] if k > 0 else 0
        best_m, best_val = -1, inf
        for m in range(size):
            if m in feas[k] and (k == 0 or not (m & prev)) and best[k][m] < best_val:
                best_m, best_val = m, best[k][m]
        if best_m >= 0:
            chosen_k, start_mask = k, best_m
            break

    masks = list(recorded_masks[:chosen_k])
    if chosen_k < n:
        m = start_mask
        for r in range(chosen_k, n):
            masks.append(m)
            if r < n - 1:
                m = parent[r][m]
    else:
        # 全部实录行均可保留
        masks = list(recorded_masks)

    rows_to_rip = [r for r in range(chosen_k, n) if woven[r]]
    suffix_count = sum(masks[r].bit_count() for r in range(chosen_k, n))
    return {
        "solvable": True,
        "retained": chosen_k,
        "masks": masks,
        "tuck_gaps": [gaps_from_mask(m, width) for m in masks],
        "suffix_tuck_count": suffix_count,
        "total_tuck_count": sum(m.bit_count() for m in masks),
        "rows_to_rip": rows_to_rip,
        "prefix_fail_row": fail_row,
        "prefix_fail_reason": fail_reason,
        "recorded_tuck_count": sum(m.bit_count() for m in recorded_masks),
    }
