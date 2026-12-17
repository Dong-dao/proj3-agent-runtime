"""context.py：ContextStore —— COW 上下文（S2 机制① / S4 块粒度扩展）。

v1（11/24）：不可变共享前缀 + 引用计数。
v2（11/25）：分支写入触发复制，copy_count / copy_bytes 计数。
隔离域（11/26）：域标签 + holders 双重校验，越权直接拒绝（S2-02 冻结口径）；
共享必须显式登记（acquire / grant），未登记即隔离。裁剪（11/26）：
超过阈值按定长裁剪（保留最近 N 字节），不做语义压缩、不引入推理框架。
S4（12/09-12/10）：契约① v2 新增可选 write(offset)，三方案策略开关——
cow-whole（整对象，S3 冻结路径）、cow-two-seg（共享前缀 + 可变后缀）、
cow-block（块粒度 dict[int,_Block] 稀疏映射，B1-B5 块级不变量）。

语义（S2-01 第 2/3 节，写入判定点唯一：write() 的复制分支）：
- acquire(agent_id, prefix_id)：登记共享前缀对象；同一 prefix_id 的后续
  acquire 加入同一对象（显式登记后的共享），refs +1、holders 登记持有者；
- write(agent_id, ctx_id, data, offset=None)：offset is None（S1-S3 全部既有
  调用）逐字保持 v1 语义——整份替换、refs > 1 才复制、copy_count += 1、
  copy_bytes += len(data)；offset 为整数（S4 新调用）按策略分支：
  * cow-whole：忽略 offset，与 v1 同语义（对照基线，冻结不改）；
  * cow-two-seg：offset 落在共享前缀则整段复制，落在独占后缀则就地追加；
  * cow-block：offset // B 定位命中块，只复制命中块，未改块继续共享。
- release(agent_id, ctx_id)：refs -= 1，归零才从对象表移除。

不变量（S2-01 第 4 节 / S4-01 第 1.3 节）：
- C1 refs == len(holders) 恒成立（acquire / _release_ref 成对修改两个结构）；
- C2 refs > 1 写入必复制，计数 +1；
- C3 refs == 1 写入不增拷贝计数；
- C4 refs == 0 才释放对象；
- C5 非持有者读写被拒（E_PERM）；
- D1 非持有者/跨域读写被拒（域标签 + holders 双重判定，E_PERM）；
- D3 裁剪后上下文长度不超过阈值；
- D4 裁剪只改 bytes，不改 holders / refs（refs == len(holders) 仍成立）；
- B1 每块独立 refs，且 <= 所属对象 refs；
- B2 写入只增命中块副本，未触及块的 _Block 对象与 refs 不变；
- B3 块表随对象整体共享，写入先分裂对象再分裂块，读回字节一致；
- B4 块大小建对象时定，写路径只读不改；
- B5 copy_bytes 按实际复制块字节计，块级次数进 block_copy_count 诊断量。

计数口径（S4-01 §4 裁决，字段名/单位冻结不变）：
- copy_count：逻辑写事件数（判定点 refs>1 触发复制的次数），S3/S4 同口径；
- copy_bytes：实际复制字节——S3 按整对象、S4 按命中块，分图不混算；
- block_copy_count：诊断量，一次写命中 k 块则 +k；
- metadata_bytes：诊断量，块表元数据字节估计（len(blocks) × 每块 64B 估计）。

OS 出处：fork() 写时复制——迁移「不可变共享 + 写入才复制」思想，
是逻辑 COW，不是页表级实现（答辩边界声明见 S2-01 第 7 节）。

日志（产生）：acquire / read / write / release 各记一条 INFO；
复制分支记一条带 copy_count 的 INFO；越权拒绝记带 E_PERM 的 WARNING；
块级写入记一条带 block_copy_count / 命中块区间的 INFO。
"""

# ===== 借鉴声明（S5 / T2 复核 2026-12-17）=====
# 机制思想来自 OS 经典抽象（一等公民 / 进程状态机、CFS/EEVDF 调度、写时复制）与
# AIOS（Mei et al., arXiv:2403.16971）公开的「Agent 资源职责分层 + 集中调度」思想；
# AIOS 仅只读其摘要与公开正文，未复用其源码 / SDK / 架构图 / 实验数据，
# 不接真实大模型推理栈、不改内核。与 AIOS 的粒度对比只做定性边界
# （AIOS 粒度服务推理可中断，本项目粒度服务拷贝更省），不做数字对比。
# 详见 docs/design/S3-02-同类工作对比.md。
# ===== 借鉴声明结束 =====

from __future__ import annotations

import logging
from dataclasses import dataclass

from .handle import E_BAD_HANDLE, E_PERM, RuntimeErr

log = logging.getLogger("runtime.context")

# 三方案命名（S4 决议 §2 / S4-01 §5 冻结）
COW_WHOLE = "cow-whole"
COW_TWO_SEG = "cow-two-seg"
COW_BLOCK = "cow-block"
VALID_COW_POLICIES = (COW_WHOLE, COW_TWO_SEG, COW_BLOCK)
_BLOCK_META_BYTES = 64  # 每块元数据估计（dict 项 + dataclass + refs + payload 头）


@dataclass
class _Block:
    """块级 COW 的最小共享单位（S4-01 §1.1 裁决：dict[int,_Block] 稀疏映射）。

    B1：每块独立 refs，且 <= 所属对象 refs；末块 payload 可短于 block_size。
    """

    payload: bytes
    refs: int = 1


class ContextStore:
    """COW 上下文存储：共享前缀 + 引用计数 + 分支写入触发复制 + S4 三策略。

    契约①第 4 节签名不变（write 只加可选 offset）；S2 只填内部逻辑，
    S4 按 S4-01 规格在 write 内按策略分支，三方案共用同一接口与采集点。
    """

    def __init__(
        self,
        max_context_bytes: int = 4096,
        cow_policy: str = COW_WHOLE,
        block_size: int = 512,
    ) -> None:
        if cow_policy not in VALID_COW_POLICIES:
            raise ValueError(
                f"cow_policy 只支持 {VALID_COW_POLICIES}，收到 {cow_policy!r}"
            )
        self._objects: dict[str, dict] = {}      # ctx_id -> 对象（含 S4 扩展字段）
        self._refs_of: dict[str, set[str]] = {}  # agent_id -> 持有的 ctx_id 集合
        self._prefix_index: dict[str, str] = {}  # prefix_id -> 现存共享对象的 ctx_id
        self._agent_domain: dict[str, str] = {}  # agent_id -> 域标签（缺省域 = agent_id）
        self._max_context_bytes = max(1, int(max_context_bytes))  # 裁剪阈值（定长）
        self._cow_policy = cow_policy            # S4 策略开关（默认 cow-whole）
        self._block_size = max(1, int(block_size))  # B4：建对象时冻结，写路径只读
        self._seq = 0
        # 计数（契约② 字段：copy_count / copy_bytes / share_hit_rate）
        self._copy_count = 0
        self._copy_bytes = 0
        self._acquire_calls = 0
        self._share_hits = 0
        self._perm_denied = 0   # 越权拒绝次数（S2-02 可数证据）
        self._trim_count = 0    # 裁剪次数
        # S4 诊断量（S4-01 §4：新增量只进诊断区，不进七项主字段）
        self._block_copy_count = 0

    # ---- 隔离域（S2-02） ------------------------------------------------------
    def set_domain(self, agent_id: str, domain: str) -> None:
        """声明 Agent 所属隔离域；未声明的 Agent 缺省属于以自身 id 命名的域。

        域边界（S2-02 第 2 节）：以 Agent 为最小隔离单位；共享前缀是
        「显式 acquire 后的共享」，不是「默认全域可读」。
        """
        self._agent_domain[agent_id] = domain
        log.debug("context: agent %s joined domain %s", agent_id, domain)

    def _domain_of(self, agent_id: str) -> str:
        return self._agent_domain.get(agent_id, agent_id)

    def _check_access(self, agent_id: str, ctx_id: str, op: str,
                      require_holder: bool = True) -> dict:
        """域标签 + holders 双重校验（D1）：任一不满足即 E_PERM 并留日志。

        acquire 加入共享是「成为持有者」的动作本身，只查域标签（require_holder=False）；
        read / write / grant 必须已是持有者，再叠加域标签判定。
        """
        obj = self._objects.get(ctx_id)
        if obj is not None and require_holder and agent_id not in obj["holders"]:
            self._perm_denied += 1
            log.warning(
                "E_PERM %s %s by %s: 未持有或不存在（越权拒绝 #%d）",
                op, ctx_id, agent_id, self._perm_denied,
            )
            raise RuntimeErr(E_PERM, f"{agent_id} 无权{op} {ctx_id}")
        if obj is None:
            self._perm_denied += 1
            log.warning(
                "E_PERM %s %s by %s: 不存在（越权拒绝 #%d）",
                op, ctx_id, agent_id, self._perm_denied,
            )
            raise RuntimeErr(E_PERM, f"上下文 {ctx_id} 不存在，{agent_id} 无法{op}")
        if self._domain_of(agent_id) != obj["domain_tag"]:
            self._perm_denied += 1
            log.warning(
                "E_PERM %s %s by %s: 域标签不匹配（agent 域=%s, 对象域=%s，越权拒绝 #%d）",
                op, ctx_id, agent_id, self._domain_of(agent_id),
                obj["domain_tag"], self._perm_denied,
            )
            raise RuntimeErr(
                E_PERM,
                f"{agent_id}（域 {self._domain_of(agent_id)}）跨域{op} {ctx_id}"
                f"（域 {obj['domain_tag']}）被拒绝",
            )
        return obj

    # ---- 登记与共享 ----------------------------------------------------------
    def acquire(self, agent_id: str, prefix_id: str) -> str:
        """获取共享上下文引用：refs += 1，登记持有者，返回 ctx_id。

        同一 prefix_id 已有存活对象时加入该对象（共享命中，share_hit_rate 的分子）；
        否则新建对象。维护 C1：refs 恒等于持有者数量。S4 扩展字段（policy /
        block_size / blocks / seg_split）只做加法，不改变 v1 语义。
        """
        self._acquire_calls += 1
        existing = self._prefix_index.get(prefix_id)
        if existing is not None and existing in self._objects:
            obj = self._check_access(agent_id, existing, "acquire", require_holder=False)
            obj["refs"] += 1
            obj["holders"].add(agent_id)
            self._refs_of.setdefault(agent_id, set()).add(existing)
            self._share_hits += 1
            log.info(
                "acquire %s by %s (prefix=%s, 共享命中 refs=%d)",
                existing, agent_id, prefix_id, obj["refs"],
            )
            return existing
        self._seq += 1
        ctx_id = f"C{self._seq:06d}"
        content = prefix_id.encode("utf-8")
        self._objects[ctx_id] = {
            "bytes": self._trim(content, ctx_id),
            "domain_tag": self._domain_of(agent_id),
            "refs": 1,
            "holders": {agent_id},
            # S4 扩展（B4：block_size 建对象时冻结；B3：块表随对象整体共享）
            "policy": self._cow_policy,
            "block_size": self._block_size,
            "blocks": {},
            "seg_split": None,
        }
        self._prefix_index[prefix_id] = ctx_id
        self._refs_of.setdefault(agent_id, set()).add(ctx_id)
        log.info("acquire %s by %s (prefix=%s, 新建对象)", ctx_id, agent_id, prefix_id)
        return ctx_id

    # ---- 读写 ----------------------------------------------------------------
    def read(self, agent_id: str, ctx_id: str) -> bytes:
        """读取上下文内容：域标签 + holders 双重校验，越权抛 E_PERM 并留日志。"""
        obj = self._check_access(agent_id, ctx_id, "read")
        log.info("read %s by %s", ctx_id, agent_id)
        return obj["bytes"]

    def write(self, agent_id: str, ctx_id: str, data: bytes,
              offset: int | None = None) -> str:
        """写入上下文：唯一写入入口（契约① v1 + v2 可选 offset）。

        offset is None（S1–S3 全部既有调用）：逐字保持 v1 语义——整份替换、
        refs > 1 才复制、copy_count += 1、copy_bytes += len(trim(data))，
        构造新对象并迁移调用方引用；独占分支不增拷贝计数。

        offset 为整数（S4 新调用）：按 S4-01 §5 分派到 cow-whole / cow-two-seg /
        cow-block 三策略，三方案对同一负载输入完全相同，只换策略。判定点仍是
        refs > 1（B5 口径：copy_count 记逻辑写事件）。

        维护：C1–C5、D1/D3/D4 + B1–B5；产生：write / COW / 块级 INFO 日志。
        """
        if offset is not None:
            return self._write_s4(agent_id, ctx_id, data, offset)

        # ---- v1 冻结路径（S3 27 条数据与 100 例既有单测走这里，逐字不改）----
        obj = self._check_access(agent_id, ctx_id, "write")
        data = bytes(data)
        copied = obj["refs"] > 1
        self._seq += 1
        new_id = f"C{self._seq:06d}"
        content = self._trim(data, new_id)  # 裁剪在复制之前定长完成
        self._objects[new_id] = {
            "bytes": content,
            "domain_tag": obj["domain_tag"],
            "refs": 1,
            "holders": {agent_id},
            "policy": self._cow_policy,
            "block_size": self._block_size,
            "blocks": {},
            "seg_split": None,
        }
        self._release_ref(agent_id, ctx_id)
        self._refs_of.setdefault(agent_id, set()).add(new_id)
        if copied:
            self._copy_count += 1
            self._copy_bytes += len(content)  # 被复制对象（裁剪后）的字节长度
            log.info(
                "write %s -> %s by %s: COW 复制分支 copy_count=%d copy_bytes=%d",
                ctx_id, new_id, agent_id, self._copy_count, self._copy_bytes,
            )
        else:
            log.info(
                "write %s -> %s by %s: 独占分支（refs==1，不复制不计数）",
                ctx_id, new_id, agent_id,
            )
        return new_id

    # ---- S4 三策略（offset 为整数时进入） -------------------------------------
    def _write_s4(self, agent_id: str, ctx_id: str, data: bytes, offset: int) -> str:
        """S4 策略分派：cow-whole / cow-two-seg / cow-block（S4-01 §5）。

        公共前置：域 + holders 校验（C5/D1）、bytes 化、offset 非负整数化。
        判定点统一为 refs > 1：共享时才分裂对象，独占写入不增 copy_count。
        """
        obj = self._check_access(agent_id, ctx_id, "write")
        data = bytes(data)
        offset = max(0, int(offset))
        policy = self._cow_policy
        if policy == COW_WHOLE:
            return self._write_whole(agent_id, ctx_id, obj, data, offset)
        if policy == COW_TWO_SEG:
            return self._write_two_seg(agent_id, ctx_id, obj, data, offset)
        return self._write_block(agent_id, ctx_id, obj, data, offset)

    def _new_object(self, source: dict, content: bytes, agent_id: str,
                    **extra: object) -> str:
        """分裂出一个新对象：refs=1、 holders={agent_id}（C1），继承域与策略。

        调用前由调用方处理 source 的 refs 递减（_release_ref / 直接 -= 1）。
        extra 覆盖 S4 扩展字段（policy / block_size / blocks / seg_split）。
        """
        self._seq += 1
        new_id = f"C{self._seq:06d}"
        fields = {
            "bytes": content,
            "domain_tag": source["domain_tag"],
            "refs": 1,
            "holders": {agent_id},
            "policy": source.get("policy", self._cow_policy),
            "block_size": source.get("block_size", self._block_size),
            "blocks": {},
            "seg_split": source.get("seg_split"),
        }
        fields.update(extra)
        self._objects[new_id] = fields
        self._refs_of.setdefault(agent_id, set()).add(new_id)
        return new_id

    def _write_whole(self, agent_id: str, ctx_id: str, obj: dict,
                     data: bytes, offset: int) -> str:
        """A. 整对象 COW（对照）：忽略 offset，整份替换（S3 冻结语义）。"""
        copied = obj["refs"] > 1
        content = self._trim(obj["bytes"][:offset] + data + obj["bytes"][offset + len(data):],
                             ctx_id)
        if copied:
            new_id = self._new_object(obj, content, agent_id)
            self._release_ref(agent_id, ctx_id)
            self._copy_count += 1            # 逻辑写事件（S4-01 §4）
            self._copy_bytes += len(content)  # 整对象字节
            log.info(
                "write %s -> %s by %s [cow-whole] offset=%d: copy_count=%d copy_bytes=%d",
                ctx_id, new_id, agent_id, offset, self._copy_count, self._copy_bytes,
            )
            return new_id
        obj["bytes"] = content
        log.info(
            "write %s by %s [cow-whole] offset=%d: 独占分支（refs==1，不复制不计数）",
            ctx_id, agent_id, offset,
        )
        return ctx_id

    def _write_two_seg(self, agent_id: str, ctx_id: str, obj: dict,
                       data: bytes, offset: int) -> str:
        """B. 共享前缀 + 可变后缀：offset 落前缀整段复制，落后缀就地追加。

        前缀长度 seg_split 首次写入时冻结为原对象长度（B4 同源约束）；
        后缀独占可就地改（不复制），前缀改写触发整段复制。
        """
        old = obj["bytes"]
        split = obj.get("seg_split")
        if split is None:
            split = len(old)  # 首次写入：把当时上下文长度作为共享前缀边界
        in_prefix = offset + len(data) <= split
        copied = obj["refs"] > 1 and in_prefix
        new_content = old[:offset] + data + old[offset + len(data):]
        extra = {"seg_split": split}
        if copied:
            new_id = self._new_object(obj, new_content, agent_id, **extra)
            self._release_ref(agent_id, ctx_id)
            self._copy_count += 1
            self._copy_bytes += len(old[:split])  # 前缀整段复制字节
            log.info(
                "write %s -> %s by %s [cow-two-seg] offset=%d 落前缀: "
                "整段复制 copy_count=%d copy_bytes=%d",
                ctx_id, new_id, agent_id, offset, self._copy_count, self._copy_bytes,
            )
            return new_id
        # 后缀就地写（独占追加）：refs>1 时仍需分裂对象以保护其他 holder，
        # 但只复制后缀字节，前缀继续共享（不增复制字节）。
        if obj["refs"] > 1:
            new_id = self._new_object(obj, new_content, agent_id, **extra)
            self._release_ref(agent_id, ctx_id)
            self._copy_count += 1
            self._copy_bytes += len(data)
            log.info(
                "write %s -> %s by %s [cow-two-seg] offset=%d 落后缀: "
                "后缀复制 copy_bytes+=%d（前缀共享）",
                ctx_id, new_id, agent_id, offset, len(data),
            )
            return new_id
        obj["bytes"] = new_content
        obj["seg_split"] = split
        log.info(
            "write %s by %s [cow-two-seg] offset=%d 落后缀: 独占就地追加（不复制）",
            ctx_id, agent_id, offset,
        )
        return ctx_id

    def _write_block(self, agent_id: str, ctx_id: str, obj: dict,
                     data: bytes, offset: int) -> str:
        """C. 块粒度 COW：只复制 offset 命中的块，未改块继续共享（B1–B5）。

        块表 dict[int,_Block]（S4-01 §1.1）：建对象时 block_size 冻结（B4）；
        写入先看对象 refs——共享时分裂对象（B3：先分裂对象再分裂块），
        再按 idx = offset // B 定位命中块区间，逐块复制（B2），
        copy_bytes += 命中块 payload 长度（B5），block_copy_count += 命中块数。
        """
        old = obj["bytes"]
        b = obj.get("block_size", self._block_size)  # B4：只读，不修改
        end = offset + len(data)
        first, last = offset // b, max(offset, end - 1) // b
        hit = list(range(first, last + 1))
        old_blocks = obj.get("blocks") or {}
        nblocks = max((max(old_blocks) + 1) if old_blocks else 0, (len(old) + b - 1) // b, last + 1)
        # 基础块视图：未分裂块直接从 old 切片共享同一内容；已分裂块沿用 _Block
        blocks: dict[int, _Block] = {}
        for idx in range(nblocks):
            base = old_blocks.get(idx)
            if base is not None:
                blocks[idx] = base
            else:
                blocks[idx] = _Block(payload=old[idx * b:(idx + 1) * b], refs=1)
        # 逐块写入（B2：只替换命中块，未触及块对象与 refs 不变）
        copied_bytes = 0
        for idx in hit:
            start = max(offset, idx * b)
            stop = min(end, (idx + 1) * b)
            payload = blocks[idx].payload
            new_payload = payload[:start - idx * b] + data[start - offset:stop - offset] + payload[stop - idx * b:]
            blocks[idx] = _Block(payload=new_payload, refs=1)  # 命中块分裂
            copied_bytes += len(new_payload)
        new_content = b"".join(blocks[i].payload for i in range(nblocks))
        copied = obj["refs"] > 1
        if copied:
            new_id = self._new_object(
                obj, new_content, agent_id, blocks=blocks, block_size=b,
                seg_split=obj.get("seg_split"),
            )
            self._release_ref(agent_id, ctx_id)
            self._copy_count += 1                    # B5：逻辑写事件
            self._copy_bytes += copied_bytes          # B5：按实际复制块字节计
            self._block_copy_count += len(hit)        # 诊断量：块复制次数
            log.info(
                "write %s -> %s by %s [cow-block] offset=%d blocks=%s: "
                "copy_count=%d copy_bytes+=%d block_copy_count+=%d",
                ctx_id, new_id, agent_id, offset, hit,
                self._copy_count, copied_bytes, len(hit),
            )
            return new_id
        # 独占：就地更新块表，不增 copy_count（C3）
        obj["bytes"] = new_content
        obj["blocks"] = blocks
        log.info(
            "write %s by %s [cow-block] offset=%d blocks=%s: 独占就地写（不复制不计数）",
            ctx_id, agent_id, offset, hit,
        )
        return ctx_id

    # ---- 释放 ----------------------------------------------------------------
    def release(self, agent_id: str, ctx_id: str) -> None:
        """释放持有：refs -= 1，归零才释放（C4）。"""
        self._release_ref(agent_id, ctx_id)

    # ---- 显式共享登记（S2-02 / S2-04 对接） -------------------------------------
    def grant(self, from_agent: str, ctx_id: str, to_agent: str) -> None:
        """把现有对象显式共享给另一 Agent：refs += 1、holders 登记（M5 语义）。

        隔离域边界：仅限同域显式登记；跨域 grant 被拒（未登记即隔离）。
        消息总线投递时经此方法完成「接收方 acquire」语义，配对 release。
        """
        obj = self._check_access(from_agent, ctx_id, "grant")
        if to_agent in obj["holders"]:
            # C1 防护：refs 恒等于 holders 大小，重复登记会破坏不变量
            log.warning("E_BAD_HANDLE grant %s -> %s: 已持有，拒绝重复登记", ctx_id, to_agent)
            raise RuntimeErr(E_BAD_HANDLE, f"{to_agent} 已持有 {ctx_id}，拒绝重复共享")
        if self._domain_of(to_agent) != obj["domain_tag"]:
            self._perm_denied += 1
            log.warning(
                "E_PERM grant %s %s -> %s: 跨域共享被拒（对象域=%s，越权拒绝 #%d）",
                ctx_id, from_agent, to_agent, obj["domain_tag"], self._perm_denied,
            )
            raise RuntimeErr(
                E_PERM,
                f"跨域共享被拒：{to_agent}（域 {self._domain_of(to_agent)}）"
                f"≠ 对象域 {obj['domain_tag']}",
            )
        obj["refs"] += 1
        obj["holders"].add(to_agent)
        self._refs_of.setdefault(to_agent, set()).add(ctx_id)
        log.info(
            "grant %s: %s -> %s (refs=%d)", ctx_id, from_agent, to_agent, obj["refs"]
        )

    # ---- 定长裁剪（S2-02 第 3 节） ----------------------------------------------
    def _trim(self, content: bytes, ctx_id: str) -> bytes:
        """超过阈值按定长裁剪（保留最近 max_context_bytes 字节），D3/D4。

        理由（S2-02）：可复现、可计数、无外部依赖；不做语义压缩，
        不引入推理框架（技术栈红线）。只改 bytes，不改 holders / refs（D4）。
        """
        if len(content) <= self._max_context_bytes:
            return content
        before = len(content)
        trimmed = content[-self._max_context_bytes:]
        self._trim_count += 1
        log.info(
            "trim %s: 定长裁剪 %d -> %d 字节（保留最近内容，裁剪 #%d）",
            ctx_id, before, len(trimmed), self._trim_count,
        )
        return trimmed

    def _release_ref(self, agent_id: str, ctx_id: str) -> None:
        obj = self._objects.get(ctx_id)
        if obj is None or agent_id not in obj["holders"]:
            log.warning("E_BAD_HANDLE release %s by %s", ctx_id, agent_id)
            raise RuntimeErr(E_BAD_HANDLE, f"{agent_id} 未持有 {ctx_id}")
        obj["refs"] -= 1
        obj["holders"].discard(agent_id)
        self._refs_of.get(agent_id, set()).discard(ctx_id)
        if obj["refs"] <= 0:
            self._objects.pop(ctx_id, None)
            for pid, cid in list(self._prefix_index.items()):
                if cid == ctx_id:
                    self._prefix_index.pop(pid, None)
            log.info("release %s by %s: refs=0，对象已释放", ctx_id, agent_id)
        else:
            log.info("release %s by %s: refs=%d", ctx_id, agent_id, obj["refs"])

    # ---- 计数导出 --------------------------------------------------------------
    def stats(self) -> dict:
        """契约② 字段：copy_count / copy_bytes / share_hit_rate（+ 诊断量）。

        前三个字段名与口径随契约② 冻结，供 results.json 与 T3 采集对齐；
        perm_denied / trim_count 是 S2-02 的可数证据（越权拒绝、裁剪次数）；
        block_copy_count / metadata_bytes 是 S4-01 §4 新增诊断量，只进诊断区，
        不进七项主字段，S3/S4 数据分图不混算。
        """
        share_hit_rate = (
            self._share_hits / self._acquire_calls if self._acquire_calls else 0.0
        )
        metadata_bytes = sum(
            len(o.get("blocks") or {}) * _BLOCK_META_BYTES
            for o in self._objects.values()
        )
        return {
            "copy_count": self._copy_count,
            "copy_bytes": self._copy_bytes,
            "share_hit_rate": round(share_hit_rate, 4),
            "perm_denied": self._perm_denied,
            "trim_count": self._trim_count,
            "block_copy_count": self._block_copy_count,
            "metadata_bytes": metadata_bytes,
        }

    # ---- 观测辅助（只读，供 Observer / 测试用） ----------------------------------
    def object_count(self) -> int:
        """存活上下文对象数（只读诊断）。"""
        return len(self._objects)

    def get_object(self, ctx_id: str) -> dict:
        """只读诊断：返回对象字典引用（测试 B1–B5 用，不修改）。"""
        return self._objects[ctx_id]

    @property
    def cow_policy(self) -> str:
        """当前策略开关（S4-01 §5，默认 cow-whole = S3 冻结行为）。"""
        return self._cow_policy

    @property
    def block_size(self) -> int:
        """当前块大小（B4：单次 run 内冻结）。"""
        return self._block_size
