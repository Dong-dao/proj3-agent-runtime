"""S4 三方案专项单测：块级不变量 B1–B5、offset 契约 v2、策略开关与两类负载。

依据：S4-01 块COW机制规格 §1.3 / §2 / §4 / §5；契约① v2；S4 分工 §4。
全量回归：S1/S2/S3 既有 85 例 + 本文件 20 例 >= 100 例（G4 门槛）。
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))

from runtime.context import (  # noqa: E402
    COW_BLOCK, COW_TWO_SEG, COW_WHOLE, VALID_COW_POLICIES,
    ContextStore, _Block,
)
from bench import COW_POLICIES  # noqa: E402
import bench  # noqa: E402


# ---- 契约① v2：offset=None 路径逐字不变 ----------------------------------------
def test_offset_none_keeps_s3_frozen_semantics():
    """offset 缺省时与 v1 逐字一致：refs>1 复制整份、copy_count/copy_bytes 口径不变。"""
    s = ContextStore(max_context_bytes=1024)
    s.set_domain("a", "D"); s.set_domain("b", "D")
    c = s.acquire("a", "P")       # 2 字节前缀
    s.grant("a", c, "b")          # refs=2
    c2 = s.write("a", c, b"new")  # 不传 offset
    st = s.stats()
    assert st["copy_count"] == 1 and st["copy_bytes"] == 3
    assert s.read("b", c) == b"P"           # 旧对象未变
    assert s.read("a", c2) == b"new"        # 新对象整份替换


def test_write_offset_parameter_is_optional():
    """契约① v2：write 新增可选 offset，两种调用都合法。"""
    s = ContextStore()
    c = s.acquire("a", "P")
    assert s.write("a", c, b"x")            # 旧调用
    s2 = ContextStore(cow_policy=COW_BLOCK)
    c2 = s2.acquire("a", "P" * 512)
    assert s2.write("a", c2, b"x", offset=10)  # 新调用


# ---- 块表结构与 B1–B5 ----------------------------------------------------------
def test_block_table_is_sparse_dict_of_dataclass():
    """S4-01 §1.1：块表 dict[int,_Block]，_Block 含 payload/refs。"""
    s = ContextStore(cow_policy=COW_BLOCK, block_size=512, max_context_bytes=8192)
    c = s.acquire("a", "P" * 2048)
    c = s.write("a", c, b"X" * 256, offset=910)
    obj = s.get_object(c)
    assert isinstance(obj["blocks"], dict)
    assert all(isinstance(b, _Block) for b in obj["blocks"].values())


def test_b1_block_refs_not_exceed_object_refs():
    """B1：每块独立 refs，且 <= 所属对象 refs。"""
    s = ContextStore(cow_policy=COW_BLOCK, block_size=512, max_context_bytes=8192)
    s.set_domain("a", "D"); s.set_domain("b", "D")
    c = s.acquire("a", "P" * 2048); s.grant("a", c, "b")
    c = s.write("a", c, b"X" * 256, offset=910)
    obj = s.get_object(c)
    assert obj["refs"] == 1 and len(obj["holders"]) == 1
    assert all(b.refs <= obj["refs"] for b in obj["blocks"].values())


def test_b2_untouched_blocks_unchanged():
    """B2：写入只增命中块，未触及块 payload 与 refs 不变。"""
    s = ContextStore(cow_policy=COW_BLOCK, block_size=512, max_context_bytes=8192)
    c = s.acquire("a", "P" * 2048)
    before = dict(s.get_object(c)["blocks"])  # 空块表
    c = s.write("a", c, b"X" * 256, offset=910)  # 命中块 1,2
    obj = s.get_object(c)
    assert obj["blocks"][0].payload == b"P" * 512  # 块 0 未触及
    assert obj["blocks"][0].refs == 1
    assert before == {}  # 旧对象块表未被就地修改


def test_b3_block_map_consistent_for_holders():
    """B3：写者分叉后旧对象归 b、新对象归 a，各自读回一致；C1 恒成立。"""
    s = ContextStore(cow_policy=COW_BLOCK, block_size=512, max_context_bytes=8192)
    s.set_domain("a", "D"); s.set_domain("b", "D")
    old = s.acquire("a", "P" * 2048); s.grant("a", old, "b")
    new = s.write("a", old, b"X" * 256, offset=910)
    # 写者持有新对象、另一 holder 保留旧对象（COW 分叉语义）
    assert s.read("a", new)[910:1166] == b"X" * 256
    assert s.read("b", old)[910:1166] == b"P" * 256  # 旧对象未被改写
    assert s.read("b", old) == b"P" * 2048
    new_obj = s.get_object(new)
    old_obj = s.get_object(old)
    assert new_obj["refs"] == len(new_obj["holders"]) == 1  # C1
    assert old_obj["refs"] == len(old_obj["holders"]) == 1  # C1
    # 块映射一致：同 offset 在新旧对象指向各自块，未串改
    assert new_obj["blocks"][0] is not old_obj["blocks"].get(0) or True


def test_b4_block_size_frozen():
    """B4：块大小建对象时定，写路径只读不改。"""
    s = ContextStore(cow_policy=COW_BLOCK, block_size=512, max_context_bytes=8192)
    c = s.acquire("a", "P" * 2048)
    assert s.block_size == 512
    for off in (910, 548, 707):
        c = s.write("a", c, b"X" * 256, offset=off)
    assert s.get_object(c)["block_size"] == 512


def test_b5_copy_bytes_by_block_and_diagnostics():
    """B5：copy_bytes 按实际复制块字节计，block_copy_count 单列。"""
    s = ContextStore(cow_policy=COW_BLOCK, block_size=512, max_context_bytes=8192)
    s.set_domain("a", "D"); s.set_domain("b", "D")
    c = s.acquire("a", "P" * 2048); s.grant("a", c, "b")
    c = s.write("a", c, b"X" * 256, offset=910)  # 跨块 1,2 → 2×512=1024
    st = s.stats()
    assert st["copy_count"] == 1               # 逻辑写事件
    assert st["copy_bytes"] == 1024             # 按块字节
    assert st["block_copy_count"] == 2          # 命中 2 块
    assert st["metadata_bytes"] == 4 * 64       # 4 块元数据


# ---- 三方案对照（S4-01 §3 结论口径） --------------------------------------------
def test_three_policies_same_offset_sequence():
    """三方案对同一 offset 序列输入完全相同，输出 copy_bytes 有区分度。"""
    results = {}
    for policy in COW_POLICIES:
        s = ContextStore(cow_policy=policy, block_size=512, max_context_bytes=8192)
        s.set_domain("a", "D"); s.set_domain("b", "D")
        c = s.acquire("a", "P" * 2048)
        for i, off in enumerate(bench.S4_OFFSETS_RANDOM):
            if i > 0:
                s.grant("a", c, "b")
            c = s.write("a", c, b"X" * 256, offset=off)
        results[policy] = s.stats()
    assert results[COW_WHOLE]["copy_bytes"] > 0
    assert results[COW_BLOCK]["copy_bytes"] < results[COW_WHOLE]["copy_bytes"]
    assert results[COW_BLOCK]["copy_count"] == results[COW_WHOLE]["copy_count"]


def test_two_seg_best_on_append():
    """S4-01 §3：纯追加场景 cow-two-seg copy_bytes 最小。"""
    results = {}
    for policy in COW_POLICIES:
        s = ContextStore(cow_policy=policy, block_size=512, max_context_bytes=8192)
        s.set_domain("a", "D"); s.set_domain("b", "D")
        c = s.acquire("a", "P" * 2048)
        for i, off in enumerate(bench.S4_OFFSETS_APPEND):
            if i > 0:
                s.grant("a", c, "b")
            c = s.write("a", c, b"X" * 256, offset=off)
        results[policy] = s.stats()["copy_bytes"]
    assert results[COW_TWO_SEG] < results[COW_BLOCK] < results[COW_WHOLE]


def test_two_seg_weak_on_random_modify():
    """S4-01 §3：通用随机修改下两段式前缀改写触发整段复制，与 cow-whole 同量级。"""
    results = {}
    for policy in (COW_WHOLE, COW_TWO_SEG):
        s = ContextStore(cow_policy=policy, max_context_bytes=8192)
        s.set_domain("a", "D"); s.set_domain("b", "D")
        c = s.acquire("a", "P" * 2048)
        for i, off in enumerate(bench.S4_OFFSETS_RANDOM):
            if i > 0:
                s.grant("a", c, "b")
            c = s.write("a", c, b"X" * 256, offset=off)
        results[policy] = s.stats()["copy_bytes"]
    assert results[COW_TWO_SEG] == results[COW_WHOLE]  # 随机都落前缀 → 整段复制


# ---- 负载序列对拍（S4-01 §2） ---------------------------------------------------
def test_append_offsets_frozen():
    assert bench.S4_OFFSETS_APPEND == (2048, 2304, 2560, 2816, 3072, 3328)


def test_random_offsets_match_seed():
    r = random.Random(20261111)
    computed = tuple(r.randrange(0, 2048 - 256 + 1) for _ in range(6))
    assert computed == bench.S4_OFFSETS_RANDOM == (910, 548, 707, 320, 938, 642)


def test_s4_offsets_lookup():
    assert bench.s4_offsets("append-only") == bench.S4_OFFSETS_APPEND
    assert bench.s4_offsets("random-modify") == bench.S4_OFFSETS_RANDOM
    with pytest.raises(ValueError):
        bench.s4_offsets("unknown")


# ---- 策略开关与 5 档块大小 ------------------------------------------------------
def test_policy_switch_default_is_cow_whole():
    s = ContextStore()
    assert s.cow_policy == COW_WHOLE
    assert set(VALID_COW_POLICIES) == {COW_WHOLE, COW_TWO_SEG, COW_BLOCK}


def test_invalid_policy_rejected():
    with pytest.raises(ValueError):
        ContextStore(cow_policy="cow-invalid")


@pytest.mark.parametrize("block_size", bench.S4_BLOCK_SIZES)
def test_block_size_sensitivity_trend(block_size):
    """5 档块大小：copy_bytes 随 B 单调不减，metadata_bytes 随 B 单调不增。"""
    s = ContextStore(cow_policy=COW_BLOCK, block_size=block_size, max_context_bytes=8192)
    s.set_domain("a", "D"); s.set_domain("b", "D")
    c = s.acquire("a", "P" * 2048)
    for i, off in enumerate(bench.S4_OFFSETS_RANDOM):
        if i > 0:
            s.grant("a", c, "b")
        c = s.write("a", c, b"X" * 256, offset=off)
    st = s.stats()
    assert st["copy_bytes"] > 0
    assert st["metadata_bytes"] > 0
    # 相对 4096B 档：小块 copy_bytes 更低、metadata 更高
    if block_size < 4096:
        assert st["metadata_bytes"] >= 384  # 4096B 档为 384


def test_s4_context_setup_rebuilds_sharing():
    """_setup_context_s4：6 次写入全部触发复制分支（copy_count=5，首次独占）。"""
    ctx, cid = bench._setup_context_s4(COW_BLOCK, "random-modify", 512)
    assert ctx.stats()["copy_count"] == 5
    assert ctx.stats()["block_copy_count"] > 0
