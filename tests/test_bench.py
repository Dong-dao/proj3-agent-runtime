"""test_bench.py：S3 三基线接线专项（T2，契约② CLI 与七项字段对齐）。

场景按 S3-01 冻结定义临时注入（不改 T3 的 bench/scenario.py），
覆盖 4 Agent DAG、spawn 动态子任务、COW 共享计数与故障注入口径。
"""

import json
import sys
from pathlib import Path

import pytest

# bench/ 是脚本目录（无 __init__.py）：显式把该目录放前面，避免导入成命名空间包
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bench"))
import bench  # noqa: E402


def _load(fault=None, prefix_bytes=512, writes=1, max_bytes=4096):
    load = {
        "tasks": [
            {"task_id": "S1", "agent_id": "agent-A1",
             "depends_on": [], "duration_ms": 20},
            {"task_id": "S2a", "agent_id": "agent-A2",
             "depends_on": ["S1"], "duration_ms": 30},
            {"task_id": "S2b", "agent_id": "agent-A2",
             "depends_on": ["S1"], "duration_ms": 30},
            {"task_id": "S2a-sub", "agent_id": "agent-A2",
             "depends_on": ["S2a"], "duration_ms": 20, "spawn_from": "S2a"},
            {"task_id": "S3", "agent_id": "agent-A3",
             "depends_on": ["S2a", "S2b"], "duration_ms": 20},
            {"task_id": "S4", "agent_id": "agent-A4",
             "depends_on": ["S3", "S2a-sub"], "duration_ms": 10},
        ],
        "prefix_bytes": prefix_bytes,
        "branch_writes": writes,
        "max_context_bytes": max_bytes,
        "fault": fault or [],
    }
    return load


METRIC_FIELDS = {
    "makespan_ms", "copy_count", "copy_bytes", "peak_rss_mb",
    "sched_overhead_pct", "recovery_ms", "affected_tasks",
}


def test_four_agent_dag_with_spawn_and_no_illegal_transition():
    """S3-01：4 Agent DAG + 动态子任务可在同一 Agent 多任务并发下运行。"""
    load = _load()
    result = bench.run_once("runtime", "L2_medium", load)
    assert result["detail"]["observer_graph_nodes"] == 6  # 含 S2a-sub
    assert result["detail"]["illegal_intercepts"] == 0
    assert result["detail"]["reclaimed_handles"] >= 4
    assert set(result["metrics"]) == METRIC_FIELDS


def test_three_baselines_distinct_metrics():
    """三基线可区分：runtime 有 COW 拷贝；serial/naive 故障字段为 null。"""
    fault = [{"agent_id": "agent-A2", "reason": "timeout", "task_id": "S2a"}]
    load = _load(fault=fault)
    serial = bench.run_once("serial", "L2_medium", load)
    naive = bench.run_once("naive", "L2_medium", load)
    runtime = bench.run_once("runtime", "L2_medium", load)
    assert runtime["metrics"]["copy_count"] > 0
    assert naive["metrics"]["copy_count"] == 0
    assert serial["metrics"]["makespan_ms"] >= naive["metrics"]["makespan_ms"]
    for entry in (serial, naive):
        assert entry["metrics"]["recovery_ms"] is None
        assert entry["metrics"]["affected_tasks"] is None
    assert runtime["metrics"]["recovery_ms"] is not None
    assert runtime["metrics"]["affected_tasks"] >= 1
    assert runtime["detail"]["fault_stats"]["failure_count"] >= 1


def test_l3_breaker_and_trim_collected():
    """L3：连续失败熔断与定长裁剪计数真实采到（不手填）。"""
    fault = [
        {"agent_id": "agent-A2", "reason": "timeout", "task_id": "S2a"},
        {"agent_id": "agent-A2", "reason": "timeout", "task_id": "S2b"},
    ]
    load = _load(fault=fault, prefix_bytes=8192, writes=4, max_bytes=4096)
    result = bench.run_once("runtime", "L3_deep", load)
    assert result["detail"]["fault_stats"]["breaker_open"] == ["agent-A2"]
    assert result["detail"]["context_stats"]["trim_count"] >= 1
    assert result["metrics"]["copy_bytes"] > 0
    assert result["metrics"]["copy_bytes"] % 4096 == 0  # 裁剪后每份 4096B


def test_cli_contract_json_fields(monkeypatch, tmp_path):
    """契约② CLI：--baseline serial,naive,runtime --repeat 3 --out 产出合法 JSON。"""
    monkeypatch.setattr(bench, "SCENARIO_LOADS", {"L1_shallow": _load()})
    out = tmp_path / "s3-l1.json"
    monkeypatch.setattr(sys, "argv", [
        "bench.py", "--baseline", "serial,naive,runtime",
        "--repeat", "3", "--out", str(out),
    ])
    bench.main()
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["meta"]["seed"] == bench.SEED
    assert data["meta"]["repeat"] == 3
    assert len(data["runs"]) == 9
    assert {r["baseline"] for r in data["runs"]} == set(bench.VALID_BASELINES)
    assert "fifo" not in {r["baseline"] for r in data["runs"]}
    assert all(r["load"] == "L1_shallow" for r in data["runs"])
    assert all(set(r["metrics"]) == METRIC_FIELDS for r in data["runs"])


def test_cli_rejects_fifo_and_never_overwrites(monkeypatch, tmp_path):
    """红线：S3 不输出 fifo 基线；原始 JSON 已存在时拒绝覆盖。"""
    monkeypatch.setattr(bench, "SCENARIO_LOADS", {"L1_shallow": _load()})
    out = tmp_path / "existing.json"
    out.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "bench.py", "--baseline", "fifo", "--repeat", "1",
        "--out", str(out),
    ])
    with pytest.raises(SystemExit):
        bench.main()  # argparse 拒绝 fifo
    monkeypatch.setattr(sys, "argv", [
        "bench.py", "--baseline", "runtime", "--repeat", "1",
        "--out", str(out),
    ])
    with pytest.raises(SystemExit):
        bench.main()  # 已存在文件拒绝覆盖
    assert out.read_text(encoding="utf-8") == "{}"


def test_build_tasks_topological_order_with_spawn():
    """依赖 S2a-sub 的 S4 在拓扑序中排在其后；spawn 任务单独分出。"""
    load = _load()
    normal, spawned, total, ordered = bench.build_tasks(load)
    assert {t.task_id for t in spawned} == {"S2a-sub"}
    assert ordered.index("S2a") < ordered.index("S2a-sub") < ordered.index("S4")
    assert total == 130.0
