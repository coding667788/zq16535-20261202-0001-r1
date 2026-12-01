"""无状态复核引擎。

所有结论都在查询时点从原始记录（证据、策略事件、担保）重算，引擎不保留任何
跨调用的缓存或中间级别。

最终等级判定（按对象分别审查）：
1. 级别门槛：入选证据的“查询时点有效级别”最小值（级别证据下限）需达到 L；
   不足部分允许由至多一张、用途指向本对象的单用途担保补差额。
2. 来源门槛：达到 L 必须使用至少 SOURCES_REQUIRED[L] 个不同独立来源组，
   同一来源组最多选一条证据；来源独立缺口单独判定，担保不能弥补。
两个门槛同时满足才授予等级 L，取可达到的最高 L；同等级下选择证据数最少、
再按证据编号字典序最小的集合。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .model import (
    LEVEL_NONE,
    MAX_LEVEL,
    MAX_ACCOUNTS,
    MAX_EVIDENCE,
    MAX_POLICY_EVENTS,
    SOURCES_REQUIRED,
    Evidence,
    Guarantee,
    PolicyEvent,
    Reason,
)

REASON_TEXT = {
    Reason.NOT_YET_REGISTERED: "查询时点尚未登记，证据不可用",
    Reason.DOWNGRADED_TO_NONE: "命中的失效条件累计降级至 0，证据在查询时点失效",
    Reason.SAME_SOURCE_NOT_CHOSEN: "与已选证据来自同一独立来源组，同组只能选一条",
    Reason.NOT_NEEDED: "证据有效，但最终等级无需使用它",
    Reason.INDEPENDENCE_GAP: "独立来源组数量不足，来源独立缺口不得由担保弥补",
    Reason.GUARANTEE_NOT_YET_REGISTERED: "担保在查询时点尚未登记",
    Reason.GUARANTEE_EXPIRED: "担保在查询时点已过失效时刻",
    Reason.GUARANTEE_WRONG_OBJECT: "担保用途指向其他对象，单用途担保不得跨对象使用",
    Reason.GUARANTEE_GAP_TOO_SMALL: "担保明确覆盖的级别差额小于实际差额",
    Reason.GUARANTEE_NOT_NEEDED: "级别差额为 0，无需动用担保",
}


# ---------------------------------------------------------------------------
# 从记录重算（一）：单条证据在查询时点的有效级别
# ---------------------------------------------------------------------------
def recompute_level(
    ev: Evidence,
    at: int,
    events: Sequence[PolicyEvent],
) -> int:
    """完全依据记录重算证据在时刻 ``at`` 的有效级别。

    步骤：查询时点未登记 -> 0；否则统计当前命中的失效事件数（事件已生效、
    证据早于恢复登记时刻），每个事件降一级，最低降到 0。
    """
    if ev.registered_at > at:
        return LEVEL_NONE

    downgrades = 0
    for event in events:
        if at < event.effective_at or not event.matches(ev):
            continue
        # 恢复以新证明登记时刻为界：恢复时刻之前登记的证据仍受影响，
        # 恢复时刻（含）之后登记的新证明不再受本事件影响。
        if event.recover_at is not None and ev.registered_at >= event.recover_at:
            continue
        downgrades += 1

    return max(LEVEL_NONE, ev.base_level - downgrades)


# ---------------------------------------------------------------------------
# 从记录重算（二）：担保在查询时点的范围与可用性
# ---------------------------------------------------------------------------
def recompute_guarantee_scope(
    g: Guarantee,
    object_id: str,
    at: int,
) -> Tuple[bool, Optional[str]]:
    """重算担保对指定对象在时刻 ``at`` 是否可用。

    返回 (是否可用, 不可用原因代码)。跨对象属于用途不符，单独给出原因。
    """
    if g.object_id != object_id:
        return False, Reason.GUARANTEE_WRONG_OBJECT
    if g.registered_at > at:
        return False, Reason.GUARANTEE_NOT_YET_REGISTERED
    if g.expires_at is not None and at >= g.expires_at:
        return False, Reason.GUARANTEE_EXPIRED
    return True, None


# ---------------------------------------------------------------------------
# 审查结果
# ---------------------------------------------------------------------------
@dataclass
class ObjectReview:
    object_id: str
    granted_level: int
    selected_evidence_ids: List[str]
    guarantee_id: Optional[str]
    evidence_levels: Dict[str, int]          # 每条候选证据的重算有效级别
    evidence_reasons: Dict[str, str]         # 未入选/失效证据的原因代码
    guarantee_reasons: Dict[str, str]        # 各担保的状态/未采用原因代码
    level_blockers: Dict[int, str]           # 高于最终等级的各等级被阻断原因代码
    gate_note: str


@dataclass
class ReviewBatch:
    query_at: int
    requested_level: Optional[int]
    results: Dict[str, ObjectReview] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# 候选生成：每个独立来源组至多取一条，枚举所有合法选法
# ---------------------------------------------------------------------------
def _group_candidates(
    usable: Dict[str, int],
    evidence_by_id: Dict[str, Evidence],
) -> List[List[Tuple[str, int]]]:
    """按来源组归并，组内按 (有效级别降序, 编号升序) 排列，并附加“不选”选项。"""
    groups: Dict[str, List[Tuple[str, int]]] = {}
    for ev_id, level in usable.items():
        groups.setdefault(evidence_by_id[ev_id].source_group, []).append((ev_id, level))

    options: List[List[Tuple[str, int]]] = []
    for group_id in sorted(groups):
        members = sorted(groups[group_id], key=lambda item: (-item[1], item[0]))
        options.append([("", -1), *members])  # ("", -1) 代表该组不选任何证据
    return options


def _iter_selections(
    options: Iterable[List[Tuple[str, int]]],
) -> Iterable[List[Tuple[str, int]]]:
    for combo in product(*options):
        picked = [item for item in combo if item[0] != ""]
        if picked:
            yield picked


def _rank_key(
    level: int,
    picked: Sequence[Tuple[str, int]],
    guarantee_id: Optional[str],
) -> Tuple[int, int, Tuple[str, ...], str]:
    # 等级最高 → 证据数最少 → 证据编号元组字典序最小 → 担保编号最小
    ids = tuple(sorted(ev_id for ev_id, _ in picked))
    return (-level, len(ids), ids, guarantee_id or "~")


def _diagnose_blockers(
    usable: Dict[str, int],
    evidence_by_id: Dict[str, Evidence],
    active_guarantees: Sequence[Guarantee],
    cap: int,
) -> Dict[int, str]:
    """对每个未授予等级给出唯一阻断原因（来源缺口单独判定，优先于级别差额）。"""
    total_groups = len({evidence_by_id[ev_id].source_group for ev_id in usable})
    max_floor = max(usable.values(), default=0)
    blockers: Dict[int, str] = {}
    for target in range(1, cap + 1):
        if total_groups < SOURCES_REQUIRED[target]:
            blockers[target] = Reason.INDEPENDENCE_GAP
            continue
        gap = target - max_floor
        if gap > 0 and not any(g.cover_gap >= gap for g in active_guarantees):
            blockers[target] = Reason.GUARANTEE_GAP_TOO_SMALL
    return blockers


# ---------------------------------------------------------------------------
# 单对象审查
# ---------------------------------------------------------------------------
def review_object(
    object_id: str,
    evidence_records: Sequence[Evidence],
    events: Sequence[PolicyEvent],
    guarantees: Sequence[Guarantee],
    at: int,
    requested_level: Optional[int] = None,
) -> ObjectReview:
    if requested_level is not None and not (LEVEL_NONE <= requested_level <= MAX_LEVEL):
        raise ValueError("申请级别必须位于 0..3")

    evidence_by_id = {ev.ev_id: ev for ev in evidence_records}

    # 1) 从记录重算每条相关证据在查询时点的有效级别
    levels: Dict[str, int] = {}
    usable: Dict[str, int] = {}
    evidence_reasons: Dict[str, str] = {}
    for ev in evidence_records:
        if ev.object_id != object_id:
            continue
        level = recompute_level(ev, at, events)
        levels[ev.ev_id] = level
        if ev.registered_at > at:
            evidence_reasons[ev.ev_id] = Reason.NOT_YET_REGISTERED
        elif level == LEVEL_NONE:
            evidence_reasons[ev.ev_id] = Reason.DOWNGRADED_TO_NONE
        else:
            usable[ev.ev_id] = level

    # 2) 从记录重算每张担保在查询时点对本对象的范围与可用性
    active_guarantees: List[Guarantee] = []
    guarantee_reasons: Dict[str, str] = {}
    for g in guarantees:
        ok, reason = recompute_guarantee_scope(g, object_id, at)
        if ok:
            active_guarantees.append(g)
        else:
            guarantee_reasons[g.guarantee_id] = reason

    # 3) 枚举“每组至多一条”的所有合法选法，找可达到的最高等级
    cap = requested_level if requested_level is not None else MAX_LEVEL
    best: Optional[Tuple[int, List[Tuple[str, int]], Optional[str]]] = None
    best_note = "无可用证据，最终等级为 0"

    options = _group_candidates(usable, evidence_by_id)
    for picked in _iter_selections(options):
        distinct_groups = {evidence_by_id[ev_id].source_group for ev_id, _ in picked}
        floor_level = min(level for _, level in picked)

        for target in range(min(cap, MAX_LEVEL), 0, -1):
            if len(distinct_groups) < SOURCES_REQUIRED[target]:
                note = (
                    f"级别 {target} 需要 {SOURCES_REQUIRED[target]} 个独立来源组，"
                    f"当前仅 {len(distinct_groups)} 个：{Reason.INDEPENDENCE_GAP}"
                )
                continue  # 来源独立缺口：担保不可弥补，单独判定
            gap = target - floor_level
            if gap <= 0:
                candidate = (target, list(picked), None)
                note = f"证据最低有效级别 {floor_level} 已覆盖级别 {target}，无需担保"
            else:
                fitting = sorted(
                    (g for g in active_guarantees if g.cover_gap >= gap),
                    key=lambda g: g.guarantee_id,
                )
                if not fitting:
                    note = (
                        f"级别 {target} 存在级别差额 {gap}，"
                        "但没有可覆盖该差额的在效单用途担保"
                    )
                    continue
                chosen_g = fitting[0]
                candidate = (target, list(picked), chosen_g.guarantee_id)
                note = (
                    f"证据最低有效级别 {floor_level}，担保 {chosen_g.guarantee_id} "
                    f"明确覆盖差额 {chosen_g.cover_gap}（实际差额 {gap}），补足至级别 {target}"
                )

            if best is None or _rank_key(*candidate) < _rank_key(*best):
                best = candidate
                best_note = note
            break  # 该选法只需考虑其可达的最高等级

    # 4) 组装最终结果与无效候选解释
    blockers = _diagnose_blockers(usable, evidence_by_id, active_guarantees, cap)
    if best is None:
        selected_ids: List[str] = []
        guarantee_id: Optional[str] = None
        granted = LEVEL_NONE
        if usable:
            best_note = (
                "全部有效证据仅来自同一独立来源组，来源独立缺口无法由担保弥补，"
                f"最终等级为 0（{Reason.INDEPENDENCE_GAP}）"
            )
    else:
        granted, picked, guarantee_id = best
        selected_ids = sorted(ev_id for ev_id, _ in picked)
        selected_set = set(selected_ids)

        for ev_id in usable:
            if ev_id in selected_set:
                continue
            chosen_same_group = next(
                (
                    other
                    for other in selected_set
                    if evidence_by_id[other].source_group
                    == evidence_by_id[ev_id].source_group
                ),
                None,
            )
            if chosen_same_group is not None:
                evidence_reasons[ev_id] = Reason.SAME_SOURCE_NOT_CHOSEN
            else:
                evidence_reasons[ev_id] = Reason.NOT_NEEDED

        for g in active_guarantees:
            if g.guarantee_id != guarantee_id:
                if g.cover_gap < max(0, granted - min(
                    (usable[i] for i in selected_ids), default=MAX_LEVEL
                )):
                    guarantee_reasons[g.guarantee_id] = Reason.GUARANTEE_GAP_TOO_SMALL
                else:
                    guarantee_reasons[g.guarantee_id] = Reason.GUARANTEE_NOT_NEEDED

    return ObjectReview(
        object_id=object_id,
        granted_level=granted,
        selected_evidence_ids=selected_ids,
        guarantee_id=guarantee_id,
        evidence_levels=levels,
        evidence_reasons=evidence_reasons,
        guarantee_reasons=guarantee_reasons,
        level_blockers=blockers,
        gate_note=best_note,
    )


# ---------------------------------------------------------------------------
# 批量审查与上限校验
# ---------------------------------------------------------------------------
def _validate_limits(
    object_ids: Sequence[str],
    evidence_records: Sequence[Evidence],
    events: Sequence[PolicyEvent],
) -> None:
    if not 1 <= len(object_ids) <= MAX_ACCOUNTS:
        raise ValueError(f"账户数量必须位于 1..{MAX_ACCOUNTS}")
    if len(evidence_records) > MAX_EVIDENCE:
        raise ValueError(f"证据数量不得超过 {MAX_EVIDENCE}")
    if len(events) > MAX_POLICY_EVENTS:
        raise ValueError(f"策略事件数量不得超过 {MAX_POLICY_EVENTS}")
    if len({ev.ev_id for ev in evidence_records}) != len(evidence_records):
        raise ValueError("证据编号必须唯一")
    if len({oid for oid in object_ids}) != len(object_ids):
        raise ValueError("账户编号不得重复")
    event_ids = [e.event_id for e in events]
    if len(set(event_ids)) != len(event_ids):
        raise ValueError("策略事件编号必须唯一")


def review(
    object_ids: Sequence[str],
    evidence_records: Sequence[Evidence],
    events: Sequence[PolicyEvent],
    guarantees: Sequence[Guarantee],
    at: int,
    requested_level: Optional[int] = None,
) -> ReviewBatch:
    """对多个账户执行无状态复核，逐对象返回审查结论。"""
    if len({g.guarantee_id for g in guarantees}) != len(guarantees):
        raise ValueError("担保编号必须唯一")
    _validate_limits(object_ids, evidence_records, events)

    batch = ReviewBatch(query_at=at, requested_level=requested_level)
    for object_id in object_ids:
        # review_object 内部对全部担保重算范围：跨对象担保会被标记为用途不符
        batch.results[object_id] = review_object(
            object_id, evidence_records, events, guarantees, at, requested_level
        )
    return batch
