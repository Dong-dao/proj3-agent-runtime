# S4 T2 块 COW 落地说明（陈苗苗 · 2026-12-10）

> 依据：S4-01 块 COW 机制规格（T1，2026-12-09）、契约① v2 `write(offset)`、S4 分工文档（12/08–12/14）、S4-COW 路线决议。
> 性质：T2 实现落地记录。核心规范以 S4-01 为准，本文件只写「规格 → 代码」的映射与验证结果。

## 1. 规格到代码映射（S4-01 §1/§5）

| S4-01 裁决 | 落地位置 | 实现说明 |
| --- | --- | --- |
| 块表 `dict[int,_Block]` 稀疏映射 | `runtime/context.py` 的 `_Block` dataclass + `obj["blocks"]` | 未采用 array（S4-01 §1.2 四条理由）；`_Block.payload` 自带长度，末块可短 |
| `write(offset=None)` 加参不改语义 | `ContextStore.write()` 首行分派 | `offset is None` 走 v1 冻结路径，逐字保持 S3 行为；`offset` 整数走 `_write_s4()` |
| 策略开关 `--cow-policy` / `--baseline` | `cow_policy` 构造参数 + `bench.py --baseline cow-*` | 默认 `cow-whole`（不加开关 = S3 冻结行为）；`VALID_COW_POLICIES` 三值校验 |
| B1 每块 refs ≤ 对象 refs | `_Block.refs` + 测试 `test_b1_*` | 分裂时 `new.refs=1`；对象 refs 变化与块 refs 独立 |
| B2 写入只增命中块 | `_write_block()` 逐块替换 | 未命中块 `_Block` 对象与 refs 不变（测试 `test_b2_*`） |
| B3 块表随对象整体共享 | `_new_object()` 先分裂对象再分裂块 | COW 分叉：写者得新对象、另一 holder 保留旧对象，读回各自一致（测试 `test_b3_*`） |
| B4 块大小冻结 | `obj["block_size"]` 建对象时定 | 写路径只读不改（测试 `test_b4_*`） |
| B5 `copy_bytes` 按实际复制块字节 | `_write_block()` 的 `copied_bytes` | `copy_count` 记逻辑写事件、块级次数进 `block_copy_count`（测试 `test_b5_*`） |

## 2. 三方案写路径

| 方案 | 入口 | 语义 |
| --- | --- | --- |
| `cow-whole` | `_write_whole()` | 忽略 offset，整份替换（S3 冻结对照） |
| `cow-two-seg` | `_write_two_seg()` | `seg_split` 冻结为首次写入时上下文长度；落前缀整段复制、落后缀就地追加（前缀共享） |
| `cow-block` | `_write_block()` | `idx = offset // B` 定位命中块区间，只复制命中块，未改块共享 |

## 3. 计数口径（S4-01 §4 消歧，字段名/单位冻结）

- `copy_count`：逻辑写事件数（`refs>1` 触发复制的次数），S3/S4 同口径可比；
- `copy_bytes`：实际复制字节——S3 按整对象、S4 按命中块，**`s3-` 与 `s4-` 分图不混算**；
- `block_copy_count` / `metadata_bytes`：S4 新增诊断量，只进 `detail.context_stats`，不进七项主字段；
  `metadata_bytes = len(blocks) × 64 B`（每块 dict 项 + dataclass + refs + payload 头的估计）。

## 4. 两类负载与对拍值（S4-01 §2）

- 基底 L2 前缀 `"P"*2048`，chunk 256 B，seed 20261111，写入 6 次；
- 纯追加 offsets：`[2048, 2304, 2560, 2816, 3072, 3328]`；
- 通用随机修改 offsets：`[910, 548, 707, 320, 938, 642]`（`random.Random(20261111).randrange(0,1793)` 对拍一致）；
- 每次写入前 `grant` 重建 `refs=2`，使 6 次写入都落在复制判定点，三方案输入完全相同。

## 5. 实测结果（Python 3.11.18，本机 Windows 调试口径）

| 方案 | 纯追加 copy_bytes | 随机修改 copy_bytes | 说明 |
| --- | --- | --- | --- |
| cow-whole | 15360 | 10240 | 整份复制，最差 |
| cow-two-seg | 1280 | 10240 | 追加最优；随机落前缀整段复制，通用性不足 |
| cow-block | 2048 | 3584 | 随机修改收益显著（核心创新） |

块大小敏感性 5 档（随机修改，`copy_bytes` 单调不减 / `metadata_bytes` 单调不增）：

| B | 256 B | 512 B | 1 KiB | 2 KiB | 4 KiB |
| --- | --- | --- | --- | --- | --- |
| copy_bytes | 2560 | 3584 | 6144 | 10240 | 10240 |
| metadata_bytes | 3072 | 1536 | 768 | 384 | 384 |

本机 `peak_rss_mb` 走 `tracemalloc`（`meta.data_source=debug_tracemalloc`），正式数据须在 openEuler 用 `getrusage` 复验。

## 6. 回归与验证

- Python 3.11.18 全量单测 **107 例全过**（S1/S2/S3 既有 85 + S4 新增 22，超 G4 的 100 例门槛）；
- 两条验收命令 `-k illegal_transition`（2 过）与 `-k cycle`（5 过）通过；
- `compileall -q runtime bench tests` 通过；
- S3 三基线回归：`serial=60ms / naive=50ms / runtime=50ms`，与冻结数据一致；
- S4 `--baseline cow-whole,cow-two-seg,cow-block` 两类负载跑通，`json.tool` 校验合法，`s4-` 前缀独立归档、未触碰 `s3-`。
- 归档文件：`results/s4-20261210-220656.json`（18 条 = 3 方案 × 2 负载 × 3 次）。注：该次归档在本机 `Python 3.13.14` 调试环境生成（本机无 3.11），正式 `peak_rss_mb` 须在 openEuler + Python 3.11 用 `getrusage` 复验；结论性 107 例回归见上条 3.11.18。

## 7. 边界声明

用户态逻辑 COW，不接真实大模型、不碰内核/eBPF/cgroup、不上 Docker；块表与每块 refs 全用标准库 `dict` / `dataclass`，零新增依赖（技术栈红线）。
