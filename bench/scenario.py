"""bench/scenario.py：S3 4 Agent 场景与三组负载（T3 实验与数据）。

依据：docs/design/S3-01-场景与负载定义.md（2026-12-02 冻结，T3 不得自行改参数）。
bench.py 读取 LOADS；每个 load_id 下是一个 load spec：
    tasks: [{task_id, agent_id, depends_on, duration_ms, spawn_from?}, ...]
    prefix_bytes / branch_writes / max_context_bytes / fault

旧接口 TASKS 保留，仅供 S1 回归自测（bench.py 回退为 s1_abc_stub），不进 G3 数据。

注：S3-01 v1.1（2026-12-07 T1 勘误）已把 L3 任务数字段从 8 修正为 7，
与第 1.1 节 DAG 及本文件逐项时长一致。本文件按显式 DAG 枚举 7 个
（S1/S2a/S2b/S2a-sub/S3/S3b/S4），不编造第 8 个任务。
"""

from __future__ import annotations

# 4 Agent 映射：S1->A1，S2a/S2b/S2a-sub->A2，S3/S3b->A3，S4->A4
# （S3-01 第 1.2 节；bench.py 也能按 task_id 前缀推导，这里显式写出便于核对）
A1, A2, A3, A4 = "agent-A1", "agent-A2", "agent-A3", "agent-A4"

# 固定控制变量（S3-01 第 2 节 / 第 3 节）：不得为数据好看改动
SEED = 20261111
REPEAT = 3

# 故障注入点（S3-01 第 2 节）：L2 只打 A2 的 S2a；L3 打 S2a + S2b 触发熔断。
# bench.py 对 L3_deep 额外把 breaker_threshold 设为 2，与这里两次注入配套。
_FAULT_L2 = [
    {"agent_id": A2, "reason": "timeout", "task_id": "S2a"},
]
_FAULT_L3 = [
    {"agent_id": A2, "reason": "timeout", "task_id": "S2a"},
    {"agent_id": A2, "reason": "timeout", "task_id": "S2b"},
]


def _task(tid, agent, deps, ms, spawn_from=None):
    """生成一条 task_spec；spawn_from 仅动态子任务填写。"""
    spec = {
        "task_id": tid,
        "agent_id": agent,
        "depends_on": list(deps),
        "duration_ms": ms,
    }
    if spawn_from is not None:
        spec["spawn_from"] = spawn_from
    return spec


# S3-01 第 2 节冻结参数表（任务时长 / 上下文前缀 / 分支写入 / 裁剪 / 故障）
LOADS = {
    "L1_shallow": {
        "tasks": [
            _task("S1", A1, [], 20),
            _task("S2a", A2, ["S1"], 30),
            _task("S2b", A2, ["S1"], 30),
            _task("S3", A3, ["S2a", "S2b"], 20),
            _task("S4", A4, ["S3"], 10),
        ],
        "prefix_bytes": 512,
        "branch_writes": 1,
        "max_context_bytes": 4096,  # L1 不触发裁剪
        "fault": [],
    },
    "L2_medium": {
        "tasks": [
            _task("S1", A1, [], 40),
            _task("S2a", A2, ["S1"], 60),
            _task("S2b", A2, ["S1"], 60),
            _task("S2a-sub", A2, ["S2a"], 20, spawn_from="S2a"),
            _task("S3", A3, ["S2a", "S2b"], 40),
            _task("S4", A4, ["S3", "S2a-sub"], 20),
        ],
        "prefix_bytes": 2048,
        "branch_writes": 2,
        "max_context_bytes": 4096,  # L2 不触发裁剪
        "fault": list(_FAULT_L2),
    },
    "L3_deep": {
        "tasks": [
            _task("S1", A1, [], 80),
            _task("S2a", A2, ["S1"], 120),
            _task("S2b", A2, ["S1"], 120),
            _task("S2a-sub", A2, ["S2a"], 40, spawn_from="S2a"),
            _task("S3", A3, ["S2a", "S2b"], 80),
            _task("S3b", A3, ["S2a", "S2b"], 40),  # 与 S3 并行，S4 等两者
            _task("S4", A4, ["S3", "S3b", "S2a-sub"], 40),
        ],
        "prefix_bytes": 8192,
        "branch_writes": 4,
        "max_context_bytes": 4096,  # L3 触发定长裁剪
        "fault": list(_FAULT_L3),
    },
}

# S1 旧接口：只用于回归自测，bench.py 在无 LOADS 时回退为 s1_abc_stub。
TASKS = [
    {"task_id": "A", "depends_on": [], "duration_ms": 30},
    {"task_id": "B", "depends_on": ["A"], "duration_ms": 20},
    {"task_id": "C", "depends_on": [], "duration_ms": 10},
]
