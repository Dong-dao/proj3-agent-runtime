# 契约②：results.json 字段表（S2 冻结版 v1）

> 交付人：董博文（T0 契约与集成 / T1 机制设计），协作：栾诗童（T3）　冻结日期：2026-11-25
> 落盘路径：`docs/contracts/results-schema.md`（覆盖 11/23 草稿）
> 状态：**S2 冻结，S3 直接复用**。本版把 11/23 草稿第 4 节两处「待确认」定死；七项指标字段、单位、采集点自此不可改，改动须走第 6 节变更记录并给出新旧口径与原因。

---

## 1. 结果结构

`results.json` 顶层包含 `meta` 和 `runs`。

| 字段 | 含义 |
|---|---|
| `meta.os` | 实验环境的操作系统版本 |
| `meta.kernel` | 内核版本 |
| `meta.python` | Python 版本 |
| `meta.seed` | 随机种子，固定为 `20261111` |
| `meta.repeat` | 每组实验的重复次数，固定为 `3` |
| `runs` | 逐次运行的结果列表，每次运行保留一条记录 |
| `runs[].baseline` | 本次运行的模式，取 `serial`、`naive` 或 `runtime` |
| `runs[].load` | 本次运行使用的负载 |
| `runs[].repeat` | 本次运行是这一组的第几次重复 |
| `runs[].metrics` | 本次运行的指标，字段见第 2 节 |

## 2. 七项指标（S2 冻结，字段名/单位/采集点不可改）

| # | 指标 | 字段名 | 定义 | 采集点 | 单位 |
|---|---|---|---|---|---|
| 1 | 总完成时间 | `makespan_ms` | 最后一个任务终止时间减去首个任务开始时间 | 调度器时间戳 | 毫秒 |
| 2 | 上下文拷贝次数 | `copy_count` | 真实发生的对象复制事件数 | `ContextStore.write()` 写入复制分支 | 次 |
| 3 | 上下文拷贝字节数 | `copy_bytes` | 所有被复制对象的字节数之和 | `ContextStore.write()` 写入复制分支 | 字节 |
| 4 | 峰值内存 | `peak_rss_mb` | 实验期间采到的最大常驻内存 | 采样线程通过 `resource.getrusage` 获取 | MB |
| 5 | 调度开销 | `sched_overhead_pct` | 调度器自身耗时除以总完成时间，再乘以 100 | 调度器计时器 | 百分比 |
| 6 | 故障恢复时间 | `recovery_ms` | 从注入失败到受影响任务重新就绪的时间 | `fault.py` 日志 | 毫秒 |
| 7 | 受影响任务数 | `affected_tasks` | 因单个任务故障而未能按时完成的任务数 | 调度器统计 | 个 |

**七项不是六项**：`copy_count` 与 `copy_bytes` 是两项独立指标，任何文档出现「六项指标」一律按合并口径错误退回。

## 3. 采集与归档规则

- S1 用 stub 模拟数据跑通脚本、JSON 输出和绘图流程；S2 起接真实 runtime，采集七项真实值。
- `recovery_ms` 和 `affected_tasks` 在 S1 未采集，JSON 中用 `null` 表示「本轮未采集」；**不用 0**，避免与「采集到 0」混淆。S2 起写入真实数值。
- 第二条基线字段值统一为 `naive`，图例写 `naive (FIFO)`；旧文档里的 `fifo` 与本字段同指一条基线，S3 全量实验只写 `naive`。
- CLI 参数口径固定为 `--baseline serial,naive,runtime --repeat 3 --out results.json`。
- 每组三次重复的原始值都保存到 `results/`；重跑时另存，原始 JSON 不覆盖、不手改、只许追加。截图命令与输出同框、带日期归档。

## 4. 两个拷贝指标采集点：定名结论

草稿第 4 节有两处写法并存（`ContextStore.copy()` 与 `ContextStore.write()` 复制分支）。按 T2 已落地的 `runtime/context.py` 实现定死：

| 项 | 结论 |
|---|---|
| 采集方法 | `ContextStore.write()` 内的写入复制分支（S1 stub 在该分支留了「S2 COW 实现后启用」注释，S2 在此计数） |
| `copy_count` | 写入且 `refs > 1` 触发复制时 +1；原地独占写入（refs == 1）不计 |
| `copy_bytes` | 复制对象的字节长度累加，与 `copy_count` 同一分支、同一时刻记 |
| 为什么不是 `copy()` | 契约①第 4 节冻结的 `ContextStore` 接口没有独立 `copy()` 方法；计数落在 `write()` 复制分支才与签名和实现一致，不新增公开方法 |
| 共享命中率 | `share_hit_rate` 作为 `stats()` 附加诊断量保留，不属于七项指标，不进 `metrics` 字段表 |

## 5. S1 → S2 变更记录（新旧口径对照）

| 项 | 旧口径（S1 草稿） | 新口径（S2 冻结） | 原因 |
|---|---|---|---|
| 两个拷贝指标采集点 | `ContextStore.copy()`（指标核对清单）与 `write()` 复制分支（契约①）并存 | 统一为 `ContextStore.write()` 写入复制分支 | 契约①无 `copy()` 方法，按 T2 实现定名，消除歧义 |
| 故障指标未采集值 | 「置 0 或留空」（核对清单）/ `null`（草稿） | 统一 `null` | 0 与「采集到 0」混淆，null 明确表示未采集 |
| 第二基线命名 | `fifo`（本周规划）与 `naive`（技术栈 6.2）并存 | 字段值 `naive`，图例 `naive (FIFO)` | 两条基线同一实现，统一字段名避免 S3 图表打架 |
| 数据来源 | stub 模拟 | 真实 runtime（S2 接 COW / 故障 / 总线 / 可观测） | S2 目标为可运行代码与计数证据 |
| 七项指标定义 | 草稿文字 | 逐项定死定义/单位/采集点 | S3 复用前不得漂移 |

## 6. 变更规则与确认

- 本契约冻结后，字段名、单位、采集点三项不可改；确需改动须在本节追加一行新旧口径与原因，并同步 `docs/design/指标口径核对清单.md` 与 T3 脚本。
- T3 脚本 `bench/` 的输出必须与本表字段逐字一致，缺一个字段或在 JSON 里改字段名视为违约。

| 角色 | 确认 | 日期 |
|---|---|---|
| 董博文（T0 冻结 / T1） | 七项口径定死，S3 复用 | 2026-11-25 |
| 栾诗童（T3 采集实现） | 七项字段与采集点已逐项核对；签名环节不列入待办（T0 12/14 裁决） | 2026-12-01 |
| 陈苗苗（T2 runtime 对接） | 七项字段与采集点逐项核对可实现；S3 bench.py 已按本契约接线，runtime 七项取各模块真实 stats()，未采集写 null | 2026-12-01 |

### 6.1 S3 实现口径裁决（T0 · 2026-12-02）

字段名、单位、七项定义均不变；以下两行只把 S1 的占位实现切到本契约已冻结的采集口径，属于实现对齐，不是口径重定。T2 / T3 如认为无法落地，须在 12/03 全量实验前提出回执，否则按本裁决执行。

| 指标 | 旧口径（S1 占位实现） | S3 执行口径 | 原因 | 对结果的影响 |
| --- | --- | --- | --- | --- |
| `peak_rss_mb` | `bench.py` 用 `tracemalloc` 峰值，只统计 Python 堆 | openEuler 上用 `resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024` 取进程最大常驻集，单位 MB；Windows 本地调试可暂用 `tracemalloc`，但必须在 `meta.data_source` 标 `debug_tracemalloc`，不进正式图表 | 契约②第 2 节采集点写死为 `resource.getrusage`；COW 节省的是对象复制，只有进程级 RSS 才能反映真实内存占用，Python 堆峰值会漏掉运行时开销 | 数值口径变化，字段名与单位不变；S1 占位数据不得与 S3 数据混在同一张图 |
| `sched_overhead_pct` | `runtime/scheduler.py` 用调度器 CPU 耗时 / 真实墙钟耗时 × 100 | 调度器 CPU 耗时（毫秒）/ `makespan_ms`（调度器模拟时钟总完成时间）× 100，仍为百分比 | 契约②定义为「调度器自身耗时 / 总完成时间」；旧实现把墙钟当分母，与结果里的 `makespan_ms` 不是同一时间基准，答辩时无法自洽 | 数值口径变化，字段名与单位不变；这是模拟时钟下的折算占比，不是墙钟占比，实验分析必须写清 |

补充约束：

- `recovery_ms` 与 `affected_tasks` 继续取 `FaultDomain.stats()`；未注入故障的 L1 与 `serial` / `naive` 基线写 `null`，不写 0。
- `copy_count` / `copy_bytes` 继续取 `ContextStore.write()` 写入复制分支，与第 4 节定名一致。
- `meta.data_source` 允许取值：`runtime_v1_v2_real`（正式）、`debug_tracemalloc`（Windows 调试，非正式证据）。
- `naive` 是每 Agent 一份完整上下文的独立基线，不是 `fifo` 的别名；`fifo` 只作为 S1 历史字段名出现。

依据：《整体规划》第八节七项指标口径、《设计理念技术路线技术栈》6.2 节、契约①第 4 节、T2 已落地的 `runtime/context.py`、11/24 队友提交审查结论、S3 分工文档 12/02 行。

### 6.2 S4 块 COW 口径裁决（T0 · 2026-12-10 落盘，2026-12-12 补记）

七项指标的**字段名、单位、采集点一律不改**。本裁决只处理 S4 按块复制带来的计数歧义与新增诊断量，落点依据 T1 规格 `docs/design/S4-01-块COW机制规格.md` §4 与 T2 实现 `runtime/context.py`（commit `122a64f`）。

| 项 | S3 冻结口径 | S4 执行口径 | 归属与可比性 |
| --- | --- | --- | --- |
| `copy_count` | 写入且 `refs>1` 触发复制时 +1（对象级一次复制＝一次） | **口径不变**，仍按逻辑写事件计：`refs>1` 命中即 +1，一次写命中 k 个块也只记 1，不按块累加 | 七项指标；S3/S4 同口径可比。决议 B5 的 `logical_write_count` 是它的别名，不新增同义字段 |
| `copy_bytes` | 整对象字节长度累加 | 按**实际复制块字节**累加（`copy_bytes += len(block.payload)`）；`cow-whole` 仍按整对象，与 S3 一致 | 七项指标；字段名/单位不变，但 S3 与 S4 语义不同，**`s3-` 与 `s4-` 必须分图，不得混算** |
| `block_copy_count` | 无 | 新增诊断量：实际发生块复制的次数（一次写命中 k 块则 +k），`cow-whole` 记 0 | 只进 `detail.context_stats`，不进 `metrics` 七项主字段 |
| `metadata_bytes` | 无 | 新增诊断量：块表元数据字节估计，`len(blocks) × 64 B` | 只进 `detail.context_stats`，不进 `metrics` 七项主字段 |
| `peak_rss_mb` | openEuler 用 `resource.getrusage`；Windows 调试可用 `tracemalloc` 并标 `debug_tracemalloc` | **口径不变**。当前 `s4-20261210-220656.json` 为 Windows + Python 3.13.14 + `debug_tracemalloc` 调试数据，**非正式证据**；正式 S4 数据须在 openEuler + Python 3.11 用 `getrusage` 复验 | 字段名/单位不变；调试数据与正式数据分图，图注标 `data_source` |
| `sched_overhead_pct` | CPU 耗时 / `makespan_ms` × 100 | 口径不变。当前 S4 三条策略的 COW 实验不采集调度耗时，JSON 写 0，**不得当作正式调度开销结论** | 同上，复验时按正式口径采 |

补充约束：

- S4 新增 `runs[].detail.cow_policy`（策略名）、`load_seq`（负载序列）、`block_size`（块大小）为诊断字段，不改 `baseline` / `load` / `metrics` 既有字段语义。当前实现由 `--baseline cow-whole|cow-two-seg|cow-block` 选择策略（见 S4-01 §5 v1.1 更正），`--block-size` 取 256/512/1024/2048/4096。
- 两类负载（纯追加 / 通用随机修改）**必须分别报数据**，禁止只报其中一类；三方案跑完全相同的 offset 序列，只换策略开关。
- `meta.data_source` 取值沿用 6.1：`runtime_v1_v2_real`（正式）、`debug_tracemalloc`（Windows 调试）。当前 S4 归档为后者。

| 角色 | 确认 | 日期 |
| --- | --- | --- |
| 董博文（T0 冻结 / T1） | 七项字段不变；S4 计数歧义与诊断量按本裁决执行；调试数据不得充正式证据 | 2026-12-10 / 补记 2026-12-12 |
| 陈苗苗（T2 实现） | 已按本裁决落地于 `runtime/context.py` 与 `bench/bench.py`，18 条 `s4-` 归档字段一致 | 2026-12-10（`122a64f`） |
| 栾诗童（T3 采集） | ＿＿＿＿（正式环境复验后签名） | ＿＿＿＿ |

依据：老师 12/06 指导意见 → `docs/design/S4-COW路线决议-块粒度主线.md`；`docs/design/S4-01-块COW机制规格.md` §4；S4 分工文档 12/10 行；T2 提交 `122a64f`。
