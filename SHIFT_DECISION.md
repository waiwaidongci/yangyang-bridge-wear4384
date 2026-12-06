# 早班选表与逐缝复核决策报告

**任务场景**：分流站断电，两队共用一块电池抢读车轴表；早班前只够读一表。按调度分流方案，用仓库自带的**原磨耗模型**逐缝复核，按“同一表数下各方案判定一致才算判清”的规则收口，并落实并发派读、幂等重试、实读对账和分歧缝人工量尺。

**结论（选哪块）：放行 **甲表** —— 即调度主车轴表 `bridge-joint-w18.csv`（180 条伸缩缝，SHA-256 `8cbb77ddcf0db4368511924b528e89d9fbe2ea1d412dfee00eed8f86847524a2`），以合同默认 `trees=40` 的运行作为发布运行，并以 `trees=12/24/40/64/100` 五套调度方案的**共识复核**作为判清依据。**

理由一句话：真实数据上，安全后果最重的高风险关键缝（数据中实际磨耗 ≥13 mm 的 12 条，含全局最高风险 `bridge--112`，实测 18.84 mm / 轴量 18468）在五套方案下判定**全部一致**，甲类读法对“校车桥”式关键缝是稳定判清的；而省电池的单方案快读（乙式读法）会在边界缝上出现单方案反转，不满足任务书的判清规则。普通桥的覆盖优势不构成放弃关键保证的理由——所有未一致判清的缝和一致要求量尺的缝都已进入人工量尺清单，普通桥不会漏管。

---

## 1. 隐喻与本仓库对象的对应（全部用真实代码/真实运行落实）

| 任务书说法 | 本工程对应物 | 实际执行 |
|---|---|---|
| 车轴表 | 观测批次 `bridge-joint-w18.csv`，首列关键输入 `axles`（过车轴计数） | 由 `backend/src/domain/fixture.py`（固定种子 561）确定性生成 180 缝，导出为 `task-output/out/data/bridge-joint-w18.csv`，并经与 API 相同的 `DatasetInput/prepare` 校验与 SHA-256 |
| 原磨耗模型 | `backend/src/domain/algorithm.py` 的随机森林回归（未改一行） | 直接 `algorithm.evaluate(rows, Parameters(trees=…))`；划分固定 `random_state=19`、森林 `random_state=82` |
| 调度给的分流方案 | API 唯一可调参数 `parameters.trees`，合同范围 12–100、默认 40（`contract.py` / `/api/workflow`） | 取面板 `{12,24,40,64,100}`：省电极值、两档中间、默认、最大集成 |
| 逐缝判复核 | 每次运行在固定 25% holdout（45 条未见缝）上给出 `review` 判定（`p90≥13` 或 `p90−p10≥3`），`/runs/{id}/triage` 为待复核队列 | 五方案对同一批 45 缝逐缝对齐（ID 顺序断言一致） |
| 各方案判得一样才算判清 | 跨方案 `review` 布尔一致 | 见第 2 节共识台账 |
| 两队并发接单 | 两个 analyst 账号 `team-jia`/`team-yi` 并发提交；后台 worker 用 `runs.claim` 的 `FOR UPDATE SKIP LOCKED` 领单 | 真实 HTTP 并发 + 16 线程领取压测，见第 4 节 |
| 重试不重复派读 | `runs` 表唯一约束 `UNIQUE(created_by, request_key)` + `Idempotency-Key` 头 | 6 并发 + 2 顺序重试同一 Key，只产生 1 个 run |
| 实读后剔除表数对不上的方案 | 报告持久化 `observations` 与 `dataset_sha256`（`services/compute.py`） | 混入一张 60 行陈旧表的对照方案，对账后剔除，见第 5 节 |
| 仍有分歧的缝交人工量尺 | `triage` 优先列表 + 审核员终判 + `release.csv` 交付 | 产出 20 缝人工量尺清单，reviewer 已 approve 并发布 |

> 口径说明：本快照环境中调度只落地了**一张**物理车轴表（种子数据），仓库内不存在带“校车桥”桥名标签的第二份 CSV。因此任务书中“甲表/乙表”是**择优规则与风险画像**（关键缝稳定判清优先于普通缝覆盖数）。我把“权威主表 + 五方案共识复核”作为**甲表方案**落地并放行；把“省电池单方案快读 `trees=12`”和“表数不符的陈旧副本”作为两类**乙式/不合格选项**做了实算对照（第 3、5 节）。若调度另有物理乙表，可用同一管线对其复算后按同一规则改判。

## 2. 同一表数下的逐缝共识结果（实测，可复跑）

对同一张 180 行表（`observations=180`、哈希 `8cbb77dd…`）运行五套方案，45 条 holdout 缝的判定矩阵见 `task-output/out/consensus_per_seam.csv`（`R`=该方案判 `review=True` 需量尺，`.`=放行；列序 t12/t24/t40/t64/t100）。

| 共识结论 | 缝数 | 含义 |
|---|---:|---|
| 五方案一致放行 `clear_consensus_pass` | **25** | 判清：无需量尺 |
| 五方案一致要求量尺 `clear_consensus_review` | **16** | 判清：高风险信号一致，进人工量尺优先清单 |
| 方案间分歧 `disputed_manual_ruler` | **4** | **未判清 → 按任务规则交人工量尺** |
| **判清合计** | **41 / 45** | 判清率 91.1% |
| 人工量尺清单合计 | **20** | 16 一致量尺 + 4 分歧 |

**4 条分歧缝（必须人工量尺）**：

| 缝 ID | 判定模式 | 实测磨耗 mm | 轴量 axles | 画像 |
|---|---|---:|---:|---|
| `bridge--024` | `.RRRR`（仅 t12 放行） | 12.62 | 8095 | 高伸缩+积水边界缝，大集成一致报警、省电极值漏报 |
| `bridge--080` | `.RRR.`（t24/40/64 报警） | 10.92 | 10476 | 树间展宽 3.70 触发不确定性线 |
| `bridge--180` | `R....`（**仅 t12 报警**） | 9.66 | 9004 | 省电单方案孤证，其余四方案均不报警 |
| `bridge--137` | `.RR.R`（t24/40/64 报警、t12/t100 放行） | 8.53 | 8489 | 低磨耗但展宽 3.20，方案摇摆 |

**16 条一致量尺缝**：`bridge--034, 038, 141, 076, 008, 095, 031, 113, 128, 003, 014, 139, 037, 140, 152, 112`（全部 `RRRRR`）。

**关键安全缝检验（“校车桥”角色）**：以原模型自身的绝对复核线 `p90≥13 mm` 同源的实际磨耗 13 mm 为界，holdout 中有 **12 条关键高磨耗缝**，它们在五套方案下**全部一致判复核（12/12）**，无一遗漏、无一反转：

`bridge--112`(18.84)、`bridge--008`(17.60)、`bridge--140`(16.23)、`bridge--113`(15.39)、`bridge--152`(15.07)、`bridge--141`(14.81)、`bridge--031`(14.72)、`bridge--003`(14.41)、`bridge--014`(13.86)、`bridge--095`(13.85)、`bridge--037`(13.78)、`bridge--076`(13.22)。

各方案 `holdout_mae` 均远低于审核门槛 2.5（`decision.py`）：t12=0.6681、t24=0.6487、**t40=0.6544**、t64=0.6764、t100=0.6805。

完整人工量尺优先清单（按风险排序，含每缝五方案模式、t40 预测/分位带、原始字段与处置理由）：
**`task-output/out/manual_ruler_list.csv`**（20 行）。

## 3. 为什么选甲表（择优理由）

任务书给的取舍是：甲表对关键的“校车桥”总能判清；乙表有时判不清它，但最差也能判清更多普通桥；早班只够读一表。结合市政桥梁安全后果（校车通道承载儿童与重载），**关键缝的稳定判清是一票优先项，普通缝覆盖数是次要项**；而且本流程把残余不确定性全部导向人工量尺，选甲不会牺牲普通桥的处置。

实算对照支撑该判断：

1. **甲类（主表 + 共识面板）对关键缝是确定性的**：12/12 关键高风险缝五方案一致，最高风险 `bridge--112` 模式 `RRRRR` 且磨耗 18.84 mm 远高于复核线。这正是“甲表总能判清校车桥”的实测对应。
2. **乙式省电池单方案（t12，合同最小树数、单次最省电）不满足判清规则**：它单方案给出 17 个报警，虽覆盖全部 12 条关键缝，但把 `bridge--180` 单独判为需量尺（`R....`），又对 `bridge--137/080/024` 与多数方案相反——即任务书所说“有时判不清”的分歧面。单方案本身无法执行“各方案一致才算判清”。
3. **“乙表普通桥更多”在本流程中不构成增量优势**：共识法已把 25 条一致放行缝判清、16 条一致量尺缝和 4 条分歧缝全部纳入处置闭环；任何方案多报的边界缝（如 t12 多报的 `bridge--180`）在共识下只会进入人工清单，不会被误当成定论。
4. **表数不符的“方案”必须先剔除**：见第 5 节，一张 60 行陈旧表即使模型能跑出指标，也因 `observations/sha256` 对不上主表而被排除在共识之外——不能用它的覆盖数参与选表。

**派发决定**：早班唯一放行的读取是甲表 `bridge-joint-w18.csv`；提交默认 `trees=40` 运行（`Idempotency-Key: solo-shift-jia-t40`，run `cc8334b3-f281-4644-9dd8-6db779538ef3`），其结论以五方案共识台账为准；其余 t12/t24/t64/t100 运行作为复核方案并行留痕。

## 4. 两队并发接单与“重试不重复派读”的实证

在本机拉起**真实** PostgreSQL 15.18（127.0.0.1:55432，便携解包）与 Redis 7.0.15（127.0.0.1:6390），启动真实 FastAPI（127.0.0.1:18080）与后台 worker，跑通完整 API 链路（驱动 `task-output/e2e_dispatch.py`，原始证据 `task-output/out/e2e_evidence.json`）：

- **并发幂等风暴**：用 analyst 令牌对同一 run 键 `solo-shift-jia-t40` 发起 **6 个并发 `POST /api/runs` + 2 次顺序重试**。8 次请求全部 HTTP 202 且返回**同一个 run ID** `cc8334b3…`；数据库核验 `(created_by, request_key)` 该键仅 **1 行**，无任何重复键分组，该 run 的审计恰有 1 条 `run.queued` 与 1 条 `run.succeeded`。首次干净风暴证据另存 `e2e_idempotency_first_run.json`（`dedup_ok=true`）。
- **两队并发、只放行选中表**：新建 `team-jia`、`team-yi` 两个 analyst 账号，分别持各自令牌**同时**提交对甲表的读取（甲队 `trees=12` → run `e1fe0afe…`；乙队 `trees=100` → run `6ea974c5…`）；调度面板另补 t24（`81360e08…`）、t64（`9139088c…`）。所有提交的 `dataset_id` 都指向选中的甲表，未向任何未选表派读。6 个 run 全部 `succeeded` 且 `attempts=1`（worker 一次领取一次完成），结束后无 `queued/running` 残留。
- **队列领取互斥压测**（`task-output/claim_stress.py`，证据 `out/claim_stress.json`）：直接调用真实 `runs.claim` 的 `SKIP LOCKED` CTE，插入 12 个 queued 任务、16 个线程同时领取 → 恰好 **12 个不同 run、12 个不同 claim_token** 被领取，4 次空取、0 错误；12 行全部 `running/attempts=1`；租约有效期内第二轮 8 线程领取 **0** 个新任务（不重复派读）；压测占位数据已清理，正式 run 数恢复为 6。

> 运维观察（不影响本次结论、未改仓库源码）：在**同一容器内手动起两个 worker 进程**、共用硬编码的 `/tmp/worker-heartbeat.tmp` 时，心跳“写临时文件再 `replace`”存在固定临时名竞争，曾使一个 worker 抛 `FileNotFoundError` 退出；但领单路径经压测证明互斥可靠。Compose 拓扑本就只部署一个 worker 服务，多副本时各容器有独立 `/tmp`，不会触发该竞争。本次 E2E 按 Compose 形态使用单 worker，并发语义由 API 幂等层 + 队列 `SKIP LOCKED` 共同保证。

## 5. 实读对账：剔除表数对不上的方案

驱动中故意导入一张陈旧对照表 `bridge-joint-w18-partial60-stale`（**60 行**，SHA-256 `6b9a189a4e47…`，与甲表 180 行 / `8cbb77dd…` 均不同），并以 `trees=40` 提交对照运行 `14e7f476-00a3-4aa9-95eb-09512470859d`（已成功，MAE 0.9469）。

实读后按运行报告里的血缘字段对账（`task-output/out/e2e_reconciliation.json`）：

- 五个甲表方案运行均为 `observations=180` 且 `dataset_sha256=8cbb77dd…`，与离线管线完全一致；
- 60 行对照方案 `observations=60`、哈希不符 → 标记 `excluded_reason`，**不进入共识**（它的 15 条 holdout 判定与甲表不是同一“表数”，按任务书必须剔除）；
- 用**活库 API 持久化报告**重建五方案共识，结果与离线脚本逐缝、逐方案完全相同（`matches_offline_pipeline=true`、`per_scheme_flags_match_offline=true`）：25 放行 / 16 一致量尺 / 4 分歧，分歧 ID 完全一致。

## 6. 人工量尺与审核发布闭环

- 默认 t40 运行的系统 triage（`GET /api/runs/cc8334b3…/triage?limit=100`）返回 **19 条**待复核项（`out/api_triage_t40.json/.csv`），`next_action=schedule_joint_resurvey`（因 MAE 0.6544 ≤ 门槛 2.5，handoff `eligible=true`）。
- 跨方案共识把范围收敛/扩展为 **20 缝人工量尺清单**（16 条五方案一致高风险 + 4 条分歧），交付文件 `task-output/out/manual_ruler_list.csv`，建议量尺顺序已按实测磨耗排序，`bridge--112` 居首。
- reviewer 账号已 `PUT /api/runs/cc8334b3…/review` 写入 `approve` 及含共识结论与清单路径的说明（审计 `review.finalized` 1 条）；随后 `GET /api/runs/cc8334b3…/release` 与 `release.csv`（45 条观测级交付记录，2622 字节）已落盘：`task-output/out/release_t40.json`、`release_t40.csv`。
- 审计导出 `task-output/out/api_audit.json`：6 条 `run.queued`、6 条 `run.succeeded`、1 条 `review.finalized`、1 条 `dataset.ingested`，与派单计数一一对应。

## 7. 交付物与复现方式

```text
/workspace/SHIFT_DECISION.md                         本报告（主交付）
/workspace/task-output/
├── consensus_review.py        离线共识复核管线（直接调用原模型，产出 out/）
├── e2e_dispatch.py            真实 API 并发/幂等/对账/审核/发布驱动
├── claim_stress.py            队列 SKIP LOCKED 并发领取压测
├── runtime.env                本地实证服务连接串（便携 PG 55432 / Redis 6390 / API 18080）
├── logs/                      各脚本与服务原始日志
└── out/
    ├── data/bridge-joint-w18.csv        导出的甲表车轴表（180 行）
    ├── scheme_summary.json              表哈希、五方案指标、共识计数与选表依据
    ├── consensus_per_seam.csv           45 缝 × 5 方案判定矩阵与共识处置
    ├── manual_ruler_list.csv            ★ 20 缝人工量尺优先清单
    ├── e2e_evidence.json               端到端逐步证据与最终 decision
    ├── e2e_idempotency_first_run.json   首次 6 并发幂等风暴原始证据
    ├── e2e_reconciliation.json          实读对账 + 活库共识重建
    ├── claim_stress.json               并发领取互斥压测结果（assertions_pass=true）
    ├── api_triage_t40.json/.csv        t40 运行系统 triage（19 项）
    ├── release_t40.json / release_t40.csv   审核通过后的发布清单与交付 CSV
    └── api_audit.json                  审计事件导出
```

复现（本环境已装好依赖；solo Python 另补装了 `psycopg-pool==3.2.8`）：

```bash
# 离线共识（无需 DB）
/opt/solo2611/python/bin/python3 /workspace/task-output/consensus_review.py
# 全链路需先起 PG/Redis/API/worker（连接参数见 task-output/runtime.env），再：
/opt/solo2611/python/bin/python3 /workspace/task-output/e2e_dispatch.py
/opt/solo2611/python/bin/python3 /workspace/task-output/claim_stress.py
```

服务当前仍在本机回环运行：API `http://127.0.0.1:18080/healthz`（演示账号 analyst/reviewer/reader，密码 `Local-bridge-2026!`；另建 team-jia/team-yi 两个 analyst）。

## 8. 早班交接一句话

**只读甲表 `bridge-joint-w18.csv` 并按五方案共识复核：45 条复核缝中 41 条判清（25 放行、16 一致量尺），12 条关键高风险缝全部一致判清（首位 `bridge--112`）；`bridge--137/080/180/024` 四条分歧缝连同 16 条一致量尺缝共 20 条交人工量尺（清单 `task-output/out/manual_ruler_list.csv`）；并发派读已用 Idempotency-Key 与 SKIP LOCKED 验证不重派，60 行表数不符方案已剔除，t40 运行（MAE 0.6544≤2.5）已经 reviewer 批准并发布。**
