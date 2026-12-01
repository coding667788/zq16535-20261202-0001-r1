"""端到端演示：构造一批账户记录，输出完整审查报告与无效候选解释。

运行：python -I -B examples/demo.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# -I 隔离模式忽略 PYTHONIOENCODING，显式固定输出编码，避免受系统代码页影响
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from account_review import REASON_TEXT, Evidence, Guarantee, PolicyEvent, review  # noqa: E402

LEVEL_NAME = {0: "0-无", 1: "1-基础", 2: "增强", 3: "强"}


def main() -> None:
    evidence = [
        # acctA：同源多签（G 组两条）+ 跨组，且一条命中降级
        Evidence("a1", "bankX", "G", 3, "acctA", 100),
        Evidence("a2", "bankX", "G", 2, "acctA", 101),
        Evidence("a3", "bankY", "H", 2, "acctA", 102),
        # acctB：恢复当天的新旧证明
        Evidence("b1", "issuerK", "K", 2, "acctB", 100),
        Evidence("b2", "issuerK", "K", 2, "acctB", 130),
        Evidence("b3", "issuerL", "L", 2, "acctB", 100),
        # acctC：只有一个独立组，担保无法补来源缺口
        Evidence("c1", "issuerP", "P", 3, "acctC", 100),
    ]
    events = [
        PolicyEvent("d1", effective_at=110, recover_at=140, source_group="G"),
        PolicyEvent("d2", effective_at=110, recover_at=130, source_group="K"),
    ]
    guarantees = [
        Guarantee("ga", "acctA", cover_gap=1, registered_at=105),
        Guarantee("gb", "acctB", cover_gap=2, registered_at=105),
        Guarantee("gc", "acctC", cover_gap=2, registered_at=105),
    ]

    batch = review(["acctA", "acctB", "acctC"], evidence, events, guarantees, at=150)
    for object_id, r in batch.results.items():
        print("=" * 64)
        print(f"账户 {object_id}  最终等级: {LEVEL_NAME[r.granted_level]}")
        print(f"  入选证据: {r.selected_evidence_ids or '（无）'}"
              f"  动用担保: {r.guarantee_id or '（无）'}")
        print(f"  门槛说明: {r.gate_note}")
        print("  证据重算级别:")
        for ev_id, level in sorted(r.evidence_levels.items()):
            extra = f"  -> {REASON_TEXT[r.evidence_reasons[ev_id]]}" \
                if ev_id in r.evidence_reasons else "  -> 入选"
            print(f"    {ev_id}: 有效级别 {LEVEL_NAME[level]}{extra}")
        print("  担保状态:")
        for gid, reason in sorted(r.guarantee_reasons.items()):
            print(f"    {gid}: {REASON_TEXT[reason]}")
        if r.level_blockers:
            print("  更高等级阻断:")
            for level in sorted(r.level_blockers):
                print(f"    级别 {LEVEL_NAME[level]}: "
                      f"{REASON_TEXT[r.level_blockers[level]]}")


if __name__ == "__main__":
    main()
