"""bench.py：S3 三基线 + S4 三方案统一实验入口（T2 陈苗苗，契约② CLI 冻结口径）。

命令（契约② 第 3 节 / S3 分工 12/02）：
    python bench/bench.py --baseline serial,naive,runtime --repeat 3 --out results/s3-*.json
    python -m json.tool results/s3-*.json > /dev/null

S4 三方案（S4-01 §5 / S4 分工 §5，`--baseline` 接受策略名，数据 s4- 前缀隔离）：
    python bench/bench.py --baseline cow-whole,cow-two-seg,cow-block --repeat 3 --out results/s4-*.json
    两类负载 append-only / random-modify 各跑一遍；每方案共用 L2 前缀 + seed 20261111；
    offset 序列固定（S4-01 §2）：append [2048..3328]，random [910,548,707,320,938,642]。

三基线（S3-01 第 2.1 节，naive 不是 fifo 的别名）：
- serial ：workers=1 + FIFO，每 Agent 一份完整上下文；排除「并行本身」；
- naive  ：workers=3 + FIFO，每 Agent 一份完整上下文、无 COW、无故障域；
           排除「每 Agent 完整上下文」的浪费（图例 naive (FIFO)）；
- runtime：workers=3 + (eligible, vd, seq)，COW 共享前缀 + 引用计数 +
           域标签校验 + 消息总线引用传递 + 故障域熔断 + 可观测导出。

七项指标全部取自真实模块 stats()（契约② 第 2/6.1 节）：
    makespan_ms / sched_overhead_pct <- Scheduler.stats()
    copy_count / copy_bytes          <- ContextStore.stats()（write() 复制分支）
    peak_rss_mb                      <- Linux: resource.getrusage；Windows 调试:
                                        tracemalloc（meta.data_source=debug_tracemalloc）
    recovery_ms / affected_tasks     <- FaultDomain.stats()；未注入故障写 null

场景适配（T3 负责 bench/scenario.py，本文件只读不写）：
- 新接口：scenario.LOADS = {load_id: {"tasks": [task_spec, ...], ...}}，
  load_id 取 L1_shallow / L2_medium / L3_deep；task_spec 字段：
    task_id, agent_id(可选，按 S3-01 前缀规则推导), depends_on, duration_ms,
    spawn_from(可选：由 TaskGraph.spawn() 注入的动态子任务)。
  load 可选参数：prefix_bytes, branch_writes, max_context_bytes, fault（列表）。
- 旧接口：仅 scenario.TASKS（S1 的 A/B/C），自动映射为单负载 s1_abc_stub，
  供回归与开发自测；S3 正式结果不使用该回退。
- --load 可指定单个/多个 load_id；缺省按 scenario 提供的全部负载各跑一遍。

红线：原始 JSON 只许追加不许覆盖（open("x")）；seed 固定 20261111；
stub 纯函数；不手填指标、不用 stub 数字冒充真实采集值。
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import tracemalloc
from datetime import datetime
from pathlib import Path

_BENCH_DIR = Path(__file__).resolve().parent
_ROOT = _BENCH_DIR.parent
for _p in (str(_BENCH_DIR), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from runtime.agent import AgentTable  # noqa: E402
from runtime.bus import MessageBus  # noqa: E402
from runtime.context import (  # noqa: E402
    COW_BLOCK, COW_TWO_SEG, COW_WHOLE, ContextStore,
)
from runtime.fault import FaultDomain  # noqa: E402
from runtime.graph import Task, TaskGraph  # noqa: E402
from runtime.observer import Observer  # noqa: E402
from runtime.resource import LLMStub, ResourceManager  # noqa: E402
from runtime.scheduler import POLICY_FIFO, POLICY_VD, Scheduler  # noqa: E402
import scenario  # noqa: E402
SCENARIO_LOADS = getattr(scenario, "LOADS", {})  # T3 尚未落 4 Agent 负载时兼容旧 TASKS
SCENARIO_TASKS = getattr(scenario, "TASKS", [])

SEED = 20261111
VALID_BASELINES = ("serial", "naive", "runtime")
# S4 三方案（S4-01 §5）：策略名同时作为 --baseline 值，数据独立 s4- 前缀
COW_POLICIES = (COW_WHOLE, COW_TWO_SEG, COW_BLOCK)
ALL_BASELINES = VALID_BASELINES + COW_POLICIES
DEFAULT_BASELINES = ",".join(VALID_BASELINES)
# S4 两类负载序列（S4-01 §2 冻结）：L2 前缀 2048B，chunk 256B，seed 20261111
S4_PREFIX_BYTES = 2048
S4_CHUNK = 256
S4_OFFSETS_APPEND = tuple(2048 + S4_CHUNK * i for i in range(6))
S4_OFFSETS_RANDOM = (910, 548, 707, 320, 938, 642)  # random.Random(20261111).randrange(0,1793) 对拍值
S4_LOADS = ("append-only", "random-modify")
S4_BLOCK_SIZES = (256, 512, 1024, 2048, 4096)  # S4-01 §3 五档
S4_BLOCK_SIZE_DEFAULT = 512

# S3-01 第 1.2 节：任务前缀 -> agent_id（不用一任务一 Agent 的 S1 简化口径）
_AGENT_BY_PREFIX = (
    ("S2a", "agent-A2"), ("S2b", "agent-A2"), ("S1", "agent-A1"),
    ("S3", "agent-A3"), ("S4", "agent-A4"),
)


def _agent_id(spec: dict) -> str:
    if spec.get("agent_id"):
        return str(spec["agent_id"])
    tid = str(spec["task_id"])
    for prefix, agent in _AGENT_BY_PREFIX:
        if tid.startswith(prefix):
            return agent
    return f"agent-{tid}"  # 旧 S1 场景兼容


def _deps(spec: dict) -> tuple[str, ...]:
    return tuple(spec.get("depends_on", spec.get("deps", ())))


def iter_loads() -> dict[str, dict]:
    """返回 {load_id: load_spec}；新场景用 scenario.LOADS，旧场景回退 TASKS。"""
    if SCENARIO_LOADS:
        return {str(k): dict(v) for k, v in SCENARIO_LOADS.items()}
    return {"s1_abc_stub": {
        "tasks": [dict(t) for t in SCENARIO_TASKS],
        "prefix_bytes": 16, "branch_writes": 1, "max_context_bytes": 4096,
        "fault": [],
    }}


def build_tasks(load: dict) -> tuple[list[Task], list[Task], float, list[str]]:
    """把负载定义转成契约① 的 Task；分出普通任务与 spawn() 动态子任务。

    应用声明（P1）：weight 取关键路径剩余长度；slice_ms 取冻结时长；
    quota 给足总预算（S3 不做配额收紧实验）。成环由 graph.spawn() 拒绝。
    """
    specs = list(load.get("tasks", ()))
    graph = TaskGraph()
    # 权重图包含动态子任务：S4 依赖 S2a-sub，缺它则关键路径算不出来。
    # 按依赖拓扑序登记（graph.add_task 要求前置已在图中）；调度器仍用 spawn 注入。
    remaining = {str(s["task_id"]): s for s in specs}
    ordered: list[dict] = []
    while remaining:
        progressed = False
        for tid, spec in list(remaining.items()):
            if all(dep in graph.nodes for dep in _deps(spec)):
                graph.add_task(Task(
                    tid, _agent_id(spec), _deps(spec),
                    1.0, float(spec["duration_ms"]), 0,
                ))
                ordered.append(spec)
                remaining.pop(tid)
                progressed = True
        if not progressed:
            raise ValueError(f"场景任务依赖无法拓扑排序: {sorted(remaining)}")
    total = sum(float(s["duration_ms"]) for s in specs)

    def make_task(spec: dict) -> Task:
        tid = str(spec["task_id"])
        return Task(
            task_id=tid,
            agent_id=_agent_id(spec),
            deps=_deps(spec),
            weight=graph.critical_path_remaining(tid) if tid in graph.nodes else 1.0,
            slice_ms=float(spec["duration_ms"]),
            quota=int(total) + 1,
        )

    normal = [
        make_task(s) for s in specs if not s.get("spawn_from")
    ]
    spawned = [
        make_task(s) for s in specs if s.get("spawn_from")
    ]
    ordered_ids = [str(s["task_id"]) for s in ordered]
    return normal, spawned, total, ordered_ids


def _peak_rss_mb(tracemalloc_peak: int) -> tuple[float, str]:
    """契约② §6.1：Linux 用 resource.getrusage，Windows 本地调试用 tracemalloc。"""
    try:
        import resource  # noqa: PLC0415 —— POSIX only, Windows 上 ImportError
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # Linux ru_maxrss 单位 KiB；macOS 为字节，按平台换算
        mb = rss / 1024 if sys.platform.startswith("linux") else rss / (1024 * 1024)
        return round(mb, 3), "runtime_v1_v2_real"
    except ImportError:
        return round(tracemalloc_peak / (1024 * 1024), 3), "debug_tracemalloc"


def _setup_context(baseline: str, load: dict, load_id: str,
                   agents: set[str]) -> tuple[ContextStore, dict[str, str]]:
    """按基线语义登记上下文：runtime 共享前缀，serial/naive 每 Agent 完整副本。

    分支写入按负载参数执行（S3-01 第 2 节），计数来自 write() 复制分支：
    - runtime：同域 agent 显式 acquire 同一 prefix，refs>1 写入触发 COW；
    - serial/naive：每 Agent 独占不同 prefix，refs==1 写入不复制
      （整份上下文在 acquire 时已分配，浪费体现在 peak_rss_mb）。
    """
    ctx = ContextStore(max_context_bytes=int(load.get("max_context_bytes", 4096)))
    prefix_bytes = int(load.get("prefix_bytes", 16))
    writes = int(load.get("branch_writes", 1))
    current: dict[str, str] = {}
    # 两阶段：先让所有 Agent 登记共享前缀（refs == Agent 数），再各自分支写入。
    # 否则首个 Agent 写入迁移引用后会把共享对象 refs 打到 0，后续 Agent 无法命中。
    for agent in sorted(agents):
        ctx.set_domain(agent, "D1")  # 同域显式共享（S2-02 未登记即隔离）
        prefix = (f"prefix-{load_id}" if baseline == "runtime"
                  else f"prefix-{load_id}-{agent}")
        current[agent] = ctx.acquire(agent, prefix)  # 共享前缀 / 独占完整副本
        content = (prefix * (prefix_bytes // len(prefix) + 1))[:prefix_bytes].encode()
    for agent in sorted(agents):
        for _ in range(max(1, writes)):
            # 分支写入：COW 判定点（S2-01，refs>1 才复制并计数）
            current[agent] = ctx.write(agent, current[agent], content)
    return ctx, current


def s4_offsets(load_seq: str) -> tuple[int, ...]:
    """S4 两类负载的固定 offset 序列（S4-01 §2，同种子可重放、对拍值冻结）。"""
    if load_seq == "append-only":
        return S4_OFFSETS_APPEND
    if load_seq == "random-modify":
        return S4_OFFSETS_RANDOM
    raise ValueError(f"未知 S4 负载序列: {load_seq!r}，可选 {S4_LOADS}")


def _setup_context_s4(policy: str, load_seq: str, block_size: int,
                      max_context_bytes: int = 8192) -> tuple[ContextStore, str]:
    """S4 三方案上下文：共用 L2 前缀 2048B + 固定 offset 序列，只换策略开关。

    两 Agent 同域共享同一前缀；每次写入前重建共享（refs=2），使 6 次写入
    全部落在 refs>1 复制分支——三方案输入完全相同，差异只来自复制粒度。
    """
    ctx = ContextStore(
        max_context_bytes=max_context_bytes,
        cow_policy=policy,
        block_size=block_size,
    )
    ctx.set_domain("a", "D1")
    ctx.set_domain("b", "D1")
    prefix = "P" * S4_PREFIX_BYTES
    cid = ctx.acquire("a", prefix)
    for i, offset in enumerate(s4_offsets(load_seq)):
        if i > 0:
            ctx.grant("a", cid, "b")  # 重建 refs=2，6 次都触发复制判定点
        cid = ctx.write("a", cid, b"X" * S4_CHUNK, offset=offset)
    return ctx, cid


def _setup_bus(load_id: str, bus_ctx: ContextStore,
               current: dict[str, str]) -> MessageBus | None:
    """runtime 基线：沿 DAG 传递 ctx_ref（引用，不做序列化拷贝，M4）。"""
    if not all(a in current for a in ("agent-A1", "agent-A2", "agent-A3", "agent-A4")):
        return None
    bus = MessageBus(context_store=bus_ctx)
    for sender, receiver in (
        ("agent-A1", "agent-A2"), ("agent-A2", "agent-A3"),
        ("agent-A3", "agent-A4"), ("agent-A2", "agent-A4"),
    ):
        bus.send(sender, receiver, current[sender])
        bus.recv(receiver)  # grant 登记引用；同域成功，引用生命周期成对
    return bus


def run_once(baseline: str, load_id: str, load: dict,
             cow_policy: str | None = None, load_seq: str | None = None,
             block_size: int = S4_BLOCK_SIZE_DEFAULT) -> dict:
    """跑一轮指定基线 × 负载，返回契约② 结构的 metrics + detail。

    S4 三方案：cow_policy 非空时用策略化 ContextStore + 固定 offset 序列，
    调度仍走 runtime（五机制），七项字段采集点不变（S4-01 §5）。
    """
    normal, spawned, total, ordered_ids = build_tasks(load)
    table = AgentTable()
    resources = ResourceManager()
    ctx: ContextStore | None = None
    fd: FaultDomain | None = None
    bus: MessageBus | None = None

    if baseline == "serial":
        sched = Scheduler(policy=POLICY_FIFO, workers=1, table=table, resources=resources)
    elif baseline == "naive":
        sched = Scheduler(policy=POLICY_FIFO, workers=3, table=table, resources=resources)
    else:  # runtime：五机制全部接入
        fd = FaultDomain(timeout_ms=1, breaker_threshold=99, max_retries=0)
        sched = Scheduler(policy=POLICY_VD, workers=3, table=table,
                          resources=resources, fault_domain=fd)

    # 任务登记：按拓扑序提交；动态子任务用 spawn()（继承 quota/weight 并重测环），
    # 保证下游 S4 登记时其依赖 S2a-sub 已入图。
    spec_by_id = {str(s["task_id"]): s for s in load.get("tasks", ())}
    task_by_id = {t.task_id: t for t in normal + spawned}
    for tid in ordered_ids:
        spec = spec_by_id[tid]
        task = task_by_id[tid]
        if spec.get("spawn_from"):
            sched.spawn(str(spec["spawn_from"]), task)
        else:
            sched.submit(task)

    agents = {t.agent_id for t in normal + spawned}
    if cow_policy is not None:
        # S4：三方案共用 runtime 调度，只替换 ContextStore 策略与写入序列
        ctx, cid = _setup_context_s4(
            cow_policy, load_seq or S4_LOADS[0], block_size,
            max_context_bytes=int(load.get("max_context_bytes", 8192)),
        )
        current: dict[str, str] = {"a": cid}
    else:
        ctx, current = _setup_context(baseline, load, load_id, agents)
    table.bind_resources(resources, ctx)
    if fd is not None:
        for agent in sorted(agents):
            fd.register(agent)
        for inject in load.get("fault", ()):  # S3-01 冻结的故障注入点
            fd.inject(
                str(inject["agent_id"]), str(inject.get("reason", "timeout")),
                inject.get("task_id"),
            )
        if load_id == "L3_deep":  # 1 次超时 + 1 次连续失败熔断
            fd._breaker_threshold = 2
        bus = _setup_bus(load_id, ctx, current)
    observer = Observer(table, resources, ctx, sched)

    tracemalloc.start()
    stats = sched.run(LLMStub())
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    peak_mb, data_source = _peak_rss_mb(peak)
    ctx_stats = ctx.stats()

    # 只读快照：可观测导出（O1：导出不改状态），取证后释放本轮上下文引用
    snap = observer.snapshot()
    for agent, cid in current.items():
        try:
            ctx.release(agent, cid)
        except Exception:  # noqa: BLE001 —— 写入迁移后的旧引用可能已释放
            pass
    for agent in agents:
        for cid in list(table.get(agent).ctx_refs):
            ctx.release(agent, cid)
        table.get(agent).ctx_refs.clear()

    fault_stats = fd.stats() if fd is not None else None
    has_fault = fd is not None and bool(load.get("fault"))
    recovery = fault_stats["recovery_ms"] if has_fault else None
    affected = fault_stats["affected_tasks"] if has_fault else None
    if baseline != "runtime":
        # serial/naive 无故障域：契约② 第 3 节「未采集写 null，不写 0」
        recovery = affected = None

    note = ""
    if baseline == "naive":
        note = "每 Agent 一份完整上下文、无 COW/故障域；整份分配不计入 COW copy_count"

    return {
        "baseline": baseline,
        "load": load_id,
        "repeat": 0,  # 由调用方回填
        "metrics": {
            "makespan_ms": round(stats["makespan_ms"], 3),
            "copy_count": ctx_stats["copy_count"],
            "copy_bytes": ctx_stats["copy_bytes"],
            "peak_rss_mb": peak_mb,
            "sched_overhead_pct": round(stats["sched_overhead_pct"], 3),
            "recovery_ms": recovery,
            "affected_tasks": affected,
        },
        "detail": {
            "policy": "vd" if baseline == "runtime" else "fifo",
            "workers": 1 if baseline == "serial" else 3,
            "waiting_ms_total": round(stats["waiting_ms_total"], 3),
            "ready_len": stats["ready_len"],
            "deadline_miss": stats["deadline_miss"],
            "transitions": stats["transitions"],
            "illegal_intercepts": stats["illegal_intercepts"],
            "reclaimed_handles": stats["reclaimed_handles"],
            "data_source": data_source,
            "context_stats": ctx_stats,
            "bus_stats": bus.stats() if bus is not None else None,
            "fault_stats": fault_stats,
            "observer_agents": len(snap["agents"]),
            "observer_graph_nodes": len(snap.get("task_graph", {}).get("nodes", {})),
            "total_slice_ms": total,
            "note": note,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="S3 三基线 / S4 三方案一键实验（契约② CLI）")
    parser.add_argument("--baseline", default=DEFAULT_BASELINES,
                        help=f"逗号分隔，可选 {','.join(ALL_BASELINES)}；"
                             f"S4 传 {','.join(COW_POLICIES)}")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--out", type=Path, help="输出 JSON 路径；缺省按时间戳写入 results/")
    parser.add_argument("--load", default=None,
                        help="S3: 逗号分隔 load_id；S4: append-only / random-modify")
    parser.add_argument("--block-size", type=int, default=S4_BLOCK_SIZE_DEFAULT,
                        help="S4 cow-block 块大小（256/512/1024/2048/4096）；默认 512")
    args = parser.parse_args()

    baselines = [b.strip() for b in args.baseline.split(",")]
    bad = [b for b in baselines if b not in ALL_BASELINES]
    if bad:
        parser.error(f"--baseline 只能使用 {','.join(ALL_BASELINES)}，收到 {bad}")
    if args.repeat < 1:
        parser.error("--repeat 必须 > 0")
    is_s4 = all(b in COW_POLICIES for b in baselines)
    if any(b in COW_POLICIES for b in baselines) and not is_s4:
        parser.error("S4 策略名不能与 S3 基线混用；S4 只传 cow-whole,cow-two-seg,cow-block")

    runs = []
    if is_s4:
        # S4：策略 × 两类负载 × repeat，数据 s4- 前缀与 s3- 严格隔离
        seqs = [x.strip() for x in args.load.split(",")] if args.load else list(S4_LOADS)
        bad_seq = [s for s in seqs if s not in S4_LOADS]
        if bad_seq:
            parser.error(f"--load S4 只支持 {S4_LOADS}，收到 {bad_seq}")
        for policy in baselines:
            for seq in seqs:
                for repeat in range(1, args.repeat + 1):
                    # 调度走 runtime（五机制），只替换上下文策略与写入序列
                    entry = run_once(
                        "runtime", f"s4-{seq}", {"tasks": [], "fault": [],
                                                  "max_context_bytes": 8192},
                        cow_policy=policy, load_seq=seq, block_size=args.block_size,
                    )
                    entry["baseline"] = policy
                    entry["load"] = seq
                    entry["repeat"] = repeat
                    entry["detail"]["cow_policy"] = policy
                    entry["detail"]["load_seq"] = seq
                    entry["detail"]["block_size"] = args.block_size
                    runs.append(entry)
    else:
        loads = iter_loads()
        if args.load:
            wanted = [x.strip() for x in args.load.split(",")]
            missing = [x for x in wanted if x not in loads]
            if missing:
                parser.error(f"--load 不存在: {missing}；可选 {sorted(loads)}")
            loads = {k: loads[k] for k in wanted}
        for load_id, load in loads.items():
            for baseline in baselines:
                for repeat in range(1, args.repeat + 1):
                    entry = run_once(baseline, load_id, load)
                    entry["repeat"] = repeat
                    runs.append(entry)

    results = {
        "meta": {
            "os": platform.platform(),
            "kernel": platform.release(),
            "python": platform.python_version(),
            "seed": SEED,
            "repeat": args.repeat,
            "data_source": ("runtime_v1_v2_real"
                            if all(r["detail"]["data_source"] == "runtime_v1_v2_real"
                                   for r in runs) else "debug_tracemalloc"),
            "load_source": ("S4-01 §2 固定 offset 序列（append-only/random-modify）"
                            if is_s4 else "bench/scenario.py（LOADS/TASKS）"),
            "note": ("契约② 七项口径；peak_rss_mb 在 Linux 取 getrusage、Windows "
                     "本地调试取 tracemalloc；sched_overhead_pct 分母为 makespan_ms；"
                     + ("S4 copy_bytes 按复制块字节计，与 s3- 分图不混算"
                        if is_s4 else "s3- 数据冻结")),
        },
        "runs": runs,
    }

    results_dir = _ROOT / "results"
    results_dir.mkdir(exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    prefix = "s4" if is_s4 else "s3"
    output_path = args.out or results_dir / f"{prefix}-{timestamp}.json"
    if output_path.exists():
        parser.error(f"结果文件已存在，原始 JSON 禁止覆盖：{output_path}")
    with output_path.open("x", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print(f"已保存 {len(runs)} 条记录：{output_path}")
    if is_s4:
        # S4 按策略 × 负载报 copy_count / copy_bytes / 诊断量（makespan 三方案不变）
        for policy in baselines:
            for seq in seqs:
                picked = [r for r in runs if r["baseline"] == policy and r["load"] == seq]
                cb = [r["metrics"]["copy_bytes"] for r in picked]
                cc = [r["metrics"]["copy_count"] for r in picked]
                md = [r["detail"]["context_stats"]["metadata_bytes"] for r in picked]
                print(f"  {policy:>12} {seq:>14}: copy_count={cc} copy_bytes={cb} metadata_bytes={md}")
    else:
        for load_id in loads:
            for baseline in baselines:
                vals = [r["metrics"]["makespan_ms"] for r in runs
                        if r["baseline"] == baseline and r["load"] == load_id]
                serial_val = next(
                    (r["metrics"]["makespan_ms"] for r in runs
                     if r["baseline"] == "serial" and r["load"] == load_id), None,
                )
                line = f"  {load_id:>12} {baseline:>8}: makespan 各次 = {vals}"
                if serial_val:
                    line += f" | 相对 serial 加速比 = {serial_val / (sum(vals) / len(vals)):.2f}x"
                print(line)


if __name__ == "__main__":
    main()
