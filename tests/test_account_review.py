"""账户证据授权审查的测试。

覆盖题目要求的场景：
1. 同源多签（同组只能选一条、择优与编号平局）
2. 担保跨对象（单用途担保不得借用，以及正常补差额路径）
3. 恢复当天（以新证明登记时刻为界的边界 tick）
4. 可逐子集检查的小案例（独立朴素枚举器对拍 + 逐子集性质断言）
另含：来源独立缺口单独判定、降级叠加至失效、无状态重算、上限校验。
"""
from __future__ import annotations

import unittest
from itertools import combinations
from typing import Dict, List, Optional, Sequence, Tuple

from account_review import (
    LEVEL_BASIC,
    LEVEL_NONE,
    MAX_ACCOUNTS,
    MAX_EVIDENCE,
    MAX_POLICY_EVENTS,
    Evidence,
    Guarantee,
    PolicyEvent,
    Reason,
    recompute_level,
    review,
    review_object,
)


# ---------------------------------------------------------------------------
# 独立朴素参考实现：直接对证据幂集做逐子集枚举，不调用引擎任何函数
# ---------------------------------------------------------------------------
def naive_level(ev: Evidence, at: int, events: Sequence[PolicyEvent]) -> int:
    if ev.registered_at > at:
        return 0
    hits = 0
    for e in events:
        if at < e.effective_at:
            continue
        if e.publisher is not None and e.publisher != ev.publisher:
            continue
        if e.source_group is not None and e.source_group != ev.source_group:
            continue
        if e.evidence_class is not None and e.evidence_class != ev.base_level:
            continue
        if e.object_id is not None and e.object_id != ev.object_id:
            continue
        if e.recover_at is not None and ev.registered_at >= e.recover_at:
            continue
        hits += 1
    return max(0, ev.base_level - hits)


def naive_active_guarantees(
    object_id: str, guarantees: Sequence[Guarantee], at: int
) -> List[Guarantee]:
    out = []
    for g in guarantees:
        if g.object_id != object_id:
            continue
        if g.registered_at > at:
            continue
        if g.expires_at is not None and at >= g.expires_at:
            continue
        out.append(g)
    return out


def naive_review(
    object_id: str,
    evidence: Sequence[Evidence],
    events: Sequence[PolicyEvent],
    guarantees: Sequence[Guarantee],
    at: int,
    requested: Optional[int] = None,
) -> Tuple[int, Tuple[str, ...], Optional[str], Dict[str, int], int]:
    """返回 (等级, 证据编号元组, 担保编号, 重算级别表, 合法选法总数)。"""
    rel = [e for e in evidence if e.object_id == object_id]
    by_id = {e.ev_id: e for e in rel}
    eff = {e.ev_id: naive_level(e, at, events) for e in rel}
    usable = sorted(i for i, lv in eff.items() if lv > 0)
    cap = requested if requested is not None else 3

    best: Optional[Tuple[Tuple, int, Tuple[str, ...], Optional[str]]] = None
    legal_count = 0
    for r in range(1, len(usable) + 1):
        for subset in combinations(usable, r):
            groups = {by_id[i].source_group for i in subset}
            if len(groups) != len(subset):
                continue  # 同组出现两条，非法选法
            legal_count += 1
            floor = min(eff[i] for i in subset)
            chosen_g: Optional[str] = None
            target = 0
            for level in range(cap, 0, -1):
                if len(groups) < level:  # 来源独立缺口，担保不可补
                    continue
                gap = level - floor
                if gap <= 0:
                    target = level
                    break
                fits = sorted(
                    (g for g in naive_active_guarantees(object_id, guarantees, at)
                     if g.cover_gap >= gap),
                    key=lambda g: g.guarantee_id,
                )
                if fits:
                    target = level
                    chosen_g = fits[0].guarantee_id
                    break
            if target == 0:
                continue
            key = (-target, len(subset), subset, chosen_g or "~")
            if best is None or key < best[0]:
                best = (key, target, subset, chosen_g)

    if best is None:
        return 0, (), None, eff, legal_count
    return best[1], best[2], best[3], eff, legal_count


class SameSourceMultiSignatureTest(unittest.TestCase):
    def test_same_group_only_one_chosen_with_id_tie_break(self):
        evidence = [
            Evidence("s1", "bankX", "G", 2, "acctB", 100),
            Evidence("s2", "bankX", "G", 1, "acctB", 101),  # 同组、更弱
            Evidence("s3", "bankY", "H", 2, "acctB", 102),
        ]
        result = review_object("acctB", evidence, [], [], at=200)

        self.assertEqual(result.granted_level, 2)
        self.assertEqual(result.selected_evidence_ids, ["s1", "s3"])
        self.assertIsNone(result.guarantee_id)
        self.assertEqual(result.evidence_levels, {"s1": 2, "s2": 1, "s3": 2})
        self.assertEqual(
            result.evidence_reasons["s2"], Reason.SAME_SOURCE_NOT_CHOSEN
        )

    def test_weaker_group_member_drags_floor(self):
        # 若同组只保留弱证据，则级别 2 的级别差额无担保可补，只能给级别 1
        evidence = [
            Evidence("s2", "bankX", "G", 1, "acctB", 101),
            Evidence("s3", "bankY", "H", 2, "acctB", 102),
        ]
        result = review_object("acctB", evidence, [], [], at=200)
        self.assertEqual(result.granted_level, 1)
        # 级别 1 只需 1 个来源组 -> 最少证据集为 1，取编号最小的 s2
        self.assertEqual(result.selected_evidence_ids, ["s2"])


class GuaranteeCrossObjectTest(unittest.TestCase):
    def test_cross_object_guarantee_unusable(self):
        evidence = [
            Evidence("c1", "issuerP", "P", 1, "acctC", 100),
            Evidence("d1", "issuerQ", "Q", 1, "acctD", 100),
            Evidence("e_a", "issuerR", "R", 1, "acctE", 100),
            Evidence("e_b", "issuerS", "S", 1, "acctE", 101),
        ]
        guarantees = [
            Guarantee("gc", "acctC", cover_gap=2, registered_at=110),
            Guarantee("gw", "acctD", cover_gap=2, registered_at=110),
            Guarantee("ge", "acctE", cover_gap=1, registered_at=110),
        ]
        batch = review(["acctC", "acctD", "acctE"], evidence, [], guarantees, at=200)

        # C 只有 1 个来源组：级别 2/3 被来源独立缺口挡住，担保也不能补
        r_c = batch.results["acctC"]
        self.assertEqual(r_c.granted_level, 1)
        self.assertEqual(r_c.guarantee_reasons["gc"], Reason.GUARANTEE_NOT_NEEDED)
        self.assertEqual(r_c.guarantee_reasons["gw"], Reason.GUARANTEE_WRONG_OBJECT)
        self.assertEqual(r_c.level_blockers[2], Reason.INDEPENDENCE_GAP)
        self.assertEqual(r_c.level_blockers[3], Reason.INDEPENDENCE_GAP)

        # D 同样无法借用 C 的担保
        r_d = batch.results["acctD"]
        self.assertEqual(r_d.guarantee_reasons["gc"], Reason.GUARANTEE_WRONG_OBJECT)
        self.assertEqual(r_d.guarantee_reasons["gw"], Reason.GUARANTEE_NOT_NEEDED)

        # E 有两个独立组但下限只有 1：本对象担保补 1 级差额 -> 级别 2
        r_e = batch.results["acctE"]
        self.assertEqual(r_e.granted_level, 2)
        self.assertEqual(r_e.guarantee_id, "ge")
        self.assertEqual(sorted(r_e.selected_evidence_ids), ["e_a", "e_b"])

    def test_guarantee_window_and_gap_size(self):
        evidence = [
            Evidence("h1", "issuerR", "R", 1, "acctH", 100),
            Evidence("h2", "issuerS", "S", 1, "acctH", 101),
        ]
        guarantees = [
            Guarantee("g_future", "acctH", 1, registered_at=300),
            Guarantee("g_expired", "acctH", 1, registered_at=50, expires_at=150),
            Guarantee("g_small", "acctH", 0 + 1, registered_at=60),  # 仅能补 1
        ]
        at = 200
        result = review_object("acctH", evidence, [], guarantees, at=at)
        self.assertEqual(result.guarantee_reasons["g_future"],
                         Reason.GUARANTEE_NOT_YET_REGISTERED)
        self.assertEqual(result.guarantee_reasons["g_expired"],
                         Reason.GUARANTEE_EXPIRED)
        # 差额为 1，g_small 足够 -> 级别 2
        self.assertEqual(result.granted_level, 2)
        self.assertEqual(result.guarantee_id, "g_small")


class RecoverySameDayTest(unittest.TestCase):
    """恢复当天：同一自然日内用 tick 区分恢复前/恢复时刻/恢复后。"""

    def setUp(self):
        self.events = [
            PolicyEvent("ev1", effective_at=110, recover_at=130, source_group="K"),
        ]
        self.evidence = [
            Evidence("v1", "issuerK", "K", 2, "acctR", registered_at=100),
            Evidence("v2", "issuerK", "K", 2, "acctR", registered_at=130),  # 边界新证明
            Evidence("u1", "issuerL", "L", 2, "acctR", registered_at=100),
        ]

    def test_before_recovery_within_same_day(self):
        at = 120
        result = review_object("acctR", self.evidence, self.events, [], at=at)
        self.assertEqual(recompute_level(self.evidence[0], at, self.events), 1)
        self.assertEqual(recompute_level(self.evidence[1], at, self.events), 0)
        self.assertEqual(result.evidence_reasons["v2"], Reason.NOT_YET_REGISTERED)
        # 级别 2 差 1 级且无担保 -> 仅级别 1；最少证据集取最强、编号最小的 u1
        self.assertEqual(result.granted_level, 1)
        self.assertEqual(result.selected_evidence_ids, ["u1"])
        self.assertEqual(result.evidence_reasons["v1"], Reason.NOT_NEEDED)

    def test_recovery_boundary_tick_new_proof_recovered(self):
        for at in (130, 140):  # 恢复时刻当 tick 与之后一致
            result = review_object("acctR", self.evidence, self.events, [], at=at)
            self.assertEqual(result.evidence_levels["v1"], 1)  # 旧证明仍降级
            self.assertEqual(result.evidence_levels["v2"], 2)  # 新证明以登记时刻为界恢复
            self.assertEqual(result.evidence_levels["u1"], 2)
            self.assertEqual(result.granted_level, 2)
            self.assertEqual(sorted(result.selected_evidence_ids), ["u1", "v2"])
            self.assertEqual(
                result.evidence_reasons["v1"], Reason.SAME_SOURCE_NOT_CHOSEN
            )


class BruteForceSmallCaseTest(unittest.TestCase):
    """3 个来源组、4 条证据、1 张担保的小案例，可逐子集检查。"""

    def setUp(self):
        self.evidence = [
            Evidence("e1", "pub1", "g1", 2, "acctA", 10),
            Evidence("e2", "pub1", "g1", 3, "acctA", 11),  # 同组更强
            Evidence("e3", "pub2", "g2", 1, "acctA", 12),
            Evidence("e4", "pub3", "g3", 2, "acctA", 13),
        ]
        self.guarantees = [Guarantee("gx", "acctA", cover_gap=2, registered_at=5)]

    def test_engine_matches_naive_exhaustive_enumeration(self):
        for requested in (None, 1, 2, 3):
            with self.subTest(requested=requested):
                result = review_object(
                    "acctA", self.evidence, [], self.guarantees, at=20,
                    requested_level=requested,
                )
                level, ids, gid, eff, legal_count = naive_review(
                    "acctA", self.evidence, [], self.guarantees, 20, requested
                )
                self.assertEqual(result.granted_level, level)
                self.assertEqual(tuple(result.selected_evidence_ids), ids)
                self.assertEqual(result.guarantee_id, gid)
                self.assertEqual(result.evidence_levels, eff)
                # 组 g1 有 2 条、g2/g3 各 1 条：合法选法 = 3*2*2 - 1 = 11
                self.assertEqual(legal_count, 11)

    def test_subset_level_properties(self):
        result = review_object(
            "acctA", self.evidence, [], self.guarantees, at=20
        )
        # 级别 3 必须 3 个独立组 -> 任何少于 3 条的子集都达不到
        self.assertEqual(result.granted_level, 3)
        self.assertEqual(len(result.selected_evidence_ids), 3)
        self.assertEqual(result.guarantee_id, "gx")  # 下限 1，担保补差额 2
        by_group = {e.ev_id: e.source_group for e in self.evidence}
        for r in (1, 2):
            for subset in combinations(sorted(by_group), r):
                groups = {by_group[i] for i in subset}
                self.assertLess(len(groups), 3)

        # 同等级、同大小下不存在编号字典序更小的合法子集
        selected = tuple(result.selected_evidence_ids)
        triples = [
            s for s in combinations(sorted(by_group), 3)
            if len({by_group[i] for i in s}) == 3
        ]
        self.assertEqual(selected, min(triples))

    def test_requested_level_two_prefers_smallest_tuple(self):
        result = review_object(
            "acctA", self.evidence, [], self.guarantees, at=20,
            requested_level=2,
        )
        self.assertEqual(result.granted_level, 2)
        self.assertEqual(result.selected_evidence_ids, ["e1", "e3"])
        self.assertEqual(result.guarantee_id, "gx")  # 下限 1，需补 1 级


class IndependenceGapTest(unittest.TestCase):
    def test_guarantee_cannot_fill_source_gap(self):
        evidence = [Evidence("f1", "pubM", "M", 3, "acctF", 100)]
        guarantees = [Guarantee("gf", "acctF", cover_gap=2, registered_at=110)]
        result = review_object("acctF", evidence, [], guarantees, at=200)
        self.assertEqual(result.granted_level, LEVEL_BASIC)
        self.assertEqual(result.level_blockers[2], Reason.INDEPENDENCE_GAP)
        self.assertEqual(result.level_blockers[3], Reason.INDEPENDENCE_GAP)
        self.assertEqual(result.guarantee_reasons["gf"], Reason.GUARANTEE_NOT_NEEDED)


class DowngradeStackingTest(unittest.TestCase):
    def test_stacking_downgrades_and_zero_becomes_invalid(self):
        evidence = [
            Evidence("i1", "pubN", "N", 3, "acctI", 100),
            Evidence("i2", "pubO", "O", 1, "acctI", 100),
        ]
        events = [
            PolicyEvent("d1", effective_at=110, recover_at=None, source_group="N"),
            PolicyEvent("d2", effective_at=120, recover_at=None, source_group="N"),
            PolicyEvent("d3", effective_at=110, recover_at=None, source_group="O"),
        ]
        result = review_object("acctI", evidence, events, [], at=130)
        self.assertEqual(result.evidence_levels["i1"], 1)  # 3 - 2
        self.assertEqual(result.evidence_levels["i2"], 0)  # 1 - 1，触底失效
        self.assertEqual(result.evidence_reasons["i2"], Reason.DOWNGRADED_TO_NONE)
        self.assertEqual(result.granted_level, 1)
        self.assertEqual(result.selected_evidence_ids, ["i1"])


class StatelessRecomputeTest(unittest.TestCase):
    def test_repeated_and_changed_queries_recompute_from_records(self):
        evidence = [Evidence("z1", "pubZ", "Z", 2, "acctZ", 100)]
        events = [PolicyEvent("k1", effective_at=150, recover_at=None, publisher="pubZ")]

        before = review_object("acctZ", evidence, events, [], at=140)
        after_a = review_object("acctZ", evidence, events, [], at=160)
        after_b = review_object("acctZ", evidence, events, [], at=160)

        self.assertEqual(before.evidence_levels["z1"], 2)
        self.assertEqual(after_a.evidence_levels["z1"], 1)
        # 两次独立调用结论一致，且不共享可变状态
        self.assertEqual(after_a.evidence_levels, after_b.evidence_levels)
        self.assertEqual(after_a.selected_evidence_ids, after_b.selected_evidence_ids)
        # 直接重算函数与审查内重算结果一致
        self.assertEqual(
            recompute_level(evidence[0], 160, events),
            after_a.evidence_levels["z1"],
        )
        # 撤掉事件记录后，同一查询时点恢复原级别
        recovered = review_object("acctZ", evidence, [], [], at=160)
        self.assertEqual(recovered.evidence_levels["z1"], 2)


class LimitsTest(unittest.TestCase):
    def _ev(self, idx: int, obj: str) -> Evidence:
        return Evidence(f"e{idx}", f"p{idx}", f"g{idx}", 1, obj, 1)

    def test_account_limit(self):
        objects = [f"acct{i}" for i in range(MAX_ACCOUNTS + 1)]
        with self.assertRaises(ValueError):
            review(objects, [self._ev(1, objects[0])], [], [], at=10)

    def test_evidence_limit(self):
        evidence = [self._ev(i, "acct1") for i in range(MAX_EVIDENCE + 1)]
        with self.assertRaises(ValueError):
            review(["acct1"], evidence, [], [], at=10)

    def test_event_limit(self):
        events = [
            PolicyEvent(f"d{i}", effective_at=5, recover_at=None)
            for i in range(MAX_POLICY_EVENTS + 1)
        ]
        with self.assertRaises(ValueError):
            review(["acct1"], [self._ev(1, "acct1")], events, [], at=10)

    def test_duplicate_ids_rejected(self):
        evidence = [
            Evidence("dup", "p1", "g1", 1, "acct1", 1),
            Evidence("dup", "p2", "g2", 1, "acct1", 2),
        ]
        with self.assertRaises(ValueError):
            review(["acct1"], evidence, [], [], at=10)
        with self.assertRaises(ValueError):
            review(["acct1"], [self._ev(1, "acct1")], [],
                   [Guarantee("dup", "acct1", 1, 1),
                    Guarantee("dup", "acct1", 1, 2)], at=10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
