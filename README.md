# 双色提花返工助手

试织双色提花时，若发现浮线过长或藏线叠位，本工具计算**最少要拆几行**并给出补织针位。

## 规则建模

- 方格图每行 W 针、共 n 行（最多 24 行 × 16 针），两个不同的非空白字符代表两色。
- 每个连续同色针段的**两端边界是天然固线点**（布边或异色段交界）。
- 段内可加藏线点（只允许段内针缝，边界缝不能录）。
- 相邻固线点之间的跨针数不得超过设定的浮线上限 L。
- 相邻两行不得在同一针缝藏线。
- 目标（字典序）：
  1. 尽量多保留从首行起的连续已织行（即最少拆行）；
  2. 在该前提下，使补织各行的藏线总数最少。

求解器 `app/solver.py` 用自底向上的子集（SOS）动态规划在掩码空间
`2^(W-1)` 上求全局最优，天然支持“前缀保留失败后继续向前拆行”的回溯，
24×16 最坏规格实测约 0.6 秒。

## 功能

- 粘贴等宽双色方格图、设置 L，SQLite 持久化图样/实录/方案。
- 逐行录入实织藏线针缝（段边界缝与针幅外录入会被拒绝；
  浮线超限等“返工理由”允许如实记录，由求解器判定拆除）。
- 后台线程异步求解；每次改变状态（录入/报拆/改 L）版本号 +1 并清空旧方案，
  迟到的计算结果按版本号丢弃，**不会恢复旧指引**。
- 从末行逐行报拆，立即移除实录并刷新剩余已织行；求解期间也可报拆。
- 图上红框标注待拆行、▼ 标注补织/实织藏线针缝。
- 从头织也无解时保留全部实录并给出提示。

## 启动（Docker Compose）

```bash
docker compose up --build
# 浏览器打开 http://localhost:8000
```

SQLite 数据保存在命名卷 `jacquard-data`（容器内 `/data/jacquard.db`）。
环境变量 `SOLVE_DELAY`（秒，默认 0）可给求解加延时，便于演示交错报拆。

## 本地开发

```bash
python3 -m pip install -r requirements.txt
JACQUARD_DB=./data/jacquard.db python3 -m app      # http://localhost:8000
python3 -m pytest -q                                # 单元 + 集成测试
```

## API 摘要

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/patterns` | 新建图样 `{grid_text, max_float}` |
| GET | `/api/patterns/<id>` | 图样全量状态（含实录与最新方案） |
| PATCH | `/api/patterns/<id>/limit` | 修改浮线上限 L |
| POST | `/api/patterns/<id>/rows/<r>/record` | 录入第 r 行藏线缝 `{gaps:[...]}` |
| POST | `/api/patterns/<id>/unravel` | 从末行报拆一条实录 |
| POST | `/api/patterns/<id>/solve` | 提交后台求解，返回 job_id |
| GET | `/api/jobs/<job_id>` | 查询任务（running/done/stale/error） |
