# proj3-agent-runtime

2026 年操作系统中西部与华南区域赛 **proj3《面向多智能体的操作系统级执行时（Agent Runtime）》** 参赛仓库（难度 A）。

队伍：海南大学 · 董博文、陈苗苗、栾诗童（3 人）

## 一句话定位

用户态 Agent Runtime 机制验证：把 Agent 当进程管、把上下文当内存管、把模型与工具当文件管，每一种管法都留下「状态不变量 + 可数的数字 + 一组基线对照」。不套现成框架、不接真实大模型做性能数据、不改内核。

## 分工认领（定稿）

| 人 | 固定职责 | 主责 | 协作 |
| --- | --- | --- | --- |
| 董博文 | T0 契约与集成（队长，不占主责名额） | T1 机制设计 | T3 实验与数据 |
| 陈苗苗 | — | T2 Runtime 实现 | T1 机制设计 |
| 栾诗童 | — | T3 实验与数据 | T2 Runtime 实现 |

T4 交付与合规由 T0 统筹、全员分摊。规则详见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 目录结构

```text
proj3-agent-runtime/
├── runtime/            # 10 个模块：agent / graph / scheduler / context /
│                       #          handle / resource / fault / bus / observer /
│                       #          __init__（均含 AIOS 借鉴声明）
├── bench/              # bench.py 三基线 + S4 三方案 CLI / scenario.py 负载 / plot.py 绘图
├── tests/              # 12 个测试文件：S1 状态机+DAG、S2 机制、S3 bench、S4 块 COW、绘图
├── docs/
│   ├── contracts/      # interface.md（契约①）、results-schema.md（契约②）
│   ├── design/         # S1–S5 设计文档、机制映射表、风险清单、周报模板
│   ├── external/       # 对外问询函与答复归档
│   ├── screenshots/    # 截图按日期归档
│   └── AI工具使用台账.md
├── results/            # s1-/s3-/s4- 原始 JSON，只追加不覆盖
├── figures/            # 对比图输出
├── requirements.lock   # 钉版依赖（pytest / matplotlib / numpy）
├── run_all.sh / run_all.bat  # 一键复现（八步：S3 三基线 + S4 三策略）
├── LICENSE / NOTICE    # Apache-2.0 与第三方声明
├── README.md
└── CONTRIBUTING.md
```

## 三份契约

1. **契约① 接口（T1→T2）**：`docs/contracts/interface.md`，2026-11-17 v1 冻结，字段可加、语义不可改；12/09 追加 v2 `write(offset)` 可选参（加参不改语义，S3 数据可比）。
2. **契约② 指标（T2→T3）**：`docs/contracts/results-schema.md`，S2（11/30）冻结七项字段与采集点；口径基准见 `docs/design/指标口径核对清单.md`；§6.2 记 S4 块 COW 口径裁决。
3. **契约③ 素材（T2/T3→T4）**：文档章节目录、截图清单、视频分镜；T2 部分见 `docs/design/S5-T2-实现侧交付与技术骨架.md`，T3 部分见 `docs/design/S5-T3-视频讲解与截图清单.md`。

## 阶段与检查点

| 阶段 | 日期 | 检查点 |
| --- | --- | --- |
| S0 启动 | 11/11–11/16 | G0 |
| S1 核心 I | 11/17–11/23 | G1 |
| S2 核心 II | 11/24–11/30 | G2 |
| S3 场景与实验 | 12/01–12/07 | G3 |
| S4 文档与规范 | 12/08–12/14 | G4 |
| S5 视频与合规 | 12/15–12/21 | G5 |
| S6 提交缓冲 | 12/22–12/27 | G6 |

两处真依赖：12/01 S3 全量实验（T2 可运行 + T3 脚本就绪）；12/15 S5 录视频（T2/T3 真实结果与图表）。

## 七项指标口径（S2 定死，S3 复用）

总完成时间（毫秒）、上下文拷贝次数（次）、上下文拷贝字节数（字节）、峰值内存（MB）、调度开销（百分比）、故障恢复时间（毫秒）、受影响任务数（个）。定义与采集点见 `docs/design/指标口径核对清单.md` 第一节。

## 运行命令

Windows 本机锁定 Python 3.11（`.venv311/Scripts/python.exe`）；openEuler 上用系统 `python3.11`。

```bash
# 全量单测（122 例）
.venv311/Scripts/python.exe -m pytest -q

# S3 三基线（serial,naive,runtime）
.venv311/Scripts/python.exe bench/bench.py --baseline serial,naive,runtime --repeat 3 --out results/s3-<日期>.json

# S4 三方案 COW（cow-whole,cow-two-seg,cow-block）
.venv311/Scripts/python.exe bench/bench.py --baseline cow-whole,cow-two-seg,cow-block --repeat 3 --out results/s4-<日期>.json

# 一键复现（八步：venv→lock→pytest→S3 bench→S3 json.tool→S3 plot→S4 bench→S4 json.tool）
PY311=.venv311/Scripts/python.exe bash run_all.sh
```

## 成果与文档索引

| 内容 | 文件 |
| --- | --- |
| 机制映射与不变量 | `docs/design/机制映射表.md`、`docs/design/六态状态机与合法转换矩阵.md`、`docs/design/设计草稿三件事.md` |
| 场景与负载 | `docs/design/S3-01-场景与负载定义.md` |
| 块 COW 规格与设计 | `docs/design/S4-01-块COW机制规格.md`、`docs/design/S4-02-块COW设计实现文档v1.md` |
| 同类工作对比 | `docs/design/S3-02-同类工作对比.md` |
| 实验章节与论文初稿 | `docs/design/S5-01-实验章节成文.md`、`docs/design/S5-02-论文初稿.md` |
| 实验分析（S3） | `docs/design/S3-实验分析与结果讨论.md` |
| 正式数据 | `results/s3-*.json`（27 条）、`results/s4-20261213-*.json`（33 条）；`s3-`/`s4-` 分图不混算 |
| 图 | `figures/s3-*.png`、`figures/s4-cow-strategy-comparison.png`、`figures/s4-block-sensitivity.png` |

## 演示视频

- 文件：`S5-proj3-演示视频-第二版.mp4`
- 百度网盘：https://pan.baidu.com/s/1-pQrBz9bhnGRoGCe8j0eyw?pwd=4zmh （提取码：`4zmh`）
- 分镜与旁白：`docs/design/S5-T1-视频分镜与旁白脚本终稿.md`（环境 / 三基线实跑 / COW 策略对比 / 块粒度 U 型图四画面）。

## 协议

- 代码：**Apache-2.0**（`LICENSE`）；第三方与借鉴声明见 `NOTICE`。
- 文档：CC-BY-SA 4.0。
- 借鉴来源（AIOS 等）在源码头部（10 个 runtime 模块）与文档（`S3-02` §5）双声明；只借职责划分思想，未复用源码/推理栈，不做数字对比。

## 合规红线

- 核心抽象（状态机、机制映射、调度依据、实验设计）本人完成并留 commit 与设计草稿。
- AI 使用一律记入 `docs/AI工具使用台账.md`。
- 截图命令与输出同框、带日期；原始 JSON 不许覆盖或手改。
- `copy_bytes` 是逻辑复制量，降幅不等于内存性能提升；`debug_tracemalloc` 调试归档不进正式图。
