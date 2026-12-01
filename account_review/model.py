"""账户证据授权审查：领域记录模型。

时间统一使用单调递增的整数时刻（tick），同一自然日内的不同 tick 可以精确
表达“恢复当天”的边界语义，避免日历日期粒度带来的歧义。所有记录均为不可变
值对象，复核引擎只读取记录、不修改记录，也不缓存任何派生结论。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

# ---------------------------------------------------------------------------
# 保证级别
# ---------------------------------------------------------------------------
LEVEL_NONE = 0      # 无保证（证据失效）
LEVEL_BASIC = 1     # 基础
LEVEL_ENHANCED = 2  # 增强
LEVEL_STRONG = 3    # 强
MAX_LEVEL = 3

# 达到级别 L 所需的不同独立来源组数量（来源独立门槛，单独判定）
SOURCES_REQUIRED = {1: 1, 2: 2, 3: 3}

# 题目给定上限
MAX_ACCOUNTS = 6
MAX_EVIDENCE = 12
MAX_POLICY_EVENTS = 5


class Reason:
    """无效/未选候选的原因代码。"""

    NOT_YET_REGISTERED = "not_yet_registered"            # 查询时点尚未登记
    DOWNGRADED_TO_NONE = "downgraded_to_none"            # 累计降级至 0，失效
    SAME_SOURCE_NOT_CHOSEN = "same_source_not_chosen"    # 同组只能选一条，已选另一条
    NOT_NEEDED = "not_needed"                            # 有效但最终等级无需它
    INDEPENDENCE_GAP = "independence_gap"                # 来源独立缺口，担保不可补

    GUARANTEE_NOT_YET_REGISTERED = "guarantee_not_yet_registered"
    GUARANTEE_EXPIRED = "guarantee_expired"
    GUARANTEE_WRONG_OBJECT = "guarantee_wrong_object"    # 担保跨对象，用途不符
    GUARANTEE_GAP_TOO_SMALL = "guarantee_gap_too_small"  # 明确担保的差额不够
    GUARANTEE_NOT_NEEDED = "guarantee_not_needed"        # 级别差额为 0，无需动用


@dataclass(frozen=True)
class Evidence:
    """一条证据声明。"""

    ev_id: str
    publisher: str
    source_group: str
    base_level: int       # 登记时刻的保证级别，1..3
    object_id: str
    registered_at: int    # 登记时刻（tick）

    def __post_init__(self) -> None:
        if not self.ev_id:
            raise ValueError("证据编号不能为空")
        if not LEVEL_BASIC <= self.base_level <= MAX_LEVEL:
            raise ValueError(f"证据 {self.ev_id} 的登记级别必须位于 1..3")
        if not self.source_group:
            raise ValueError(f"证据 {self.ev_id} 缺少独立来源组")


@dataclass(frozen=True)
class PolicyEvent:
    """失效/恢复策略事件（针对一类证据）。

    - ``effective_at`` 起，命中匹配条件的证据降一级；多个命中事件叠加降级。
    - ``recover_at`` 为 None 表示持续失效；否则“恢复以新证明登记时刻为界”：
      证据 ``registered_at < recover_at`` 的仍受降级影响，
      ``registered_at >= recover_at`` 的新证明不再受本事件影响。
    - 各匹配字段为 None 表示该维度通配；``evidence_class`` 按登记级别
      （即证据所属的一类）匹配。
    """

    event_id: str
    effective_at: int
    recover_at: Optional[int]
    publisher: Optional[str] = None
    source_group: Optional[str] = None
    evidence_class: Optional[int] = None
    object_id: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.event_id:
            raise ValueError("策略事件编号不能为空")
        if self.recover_at is not None and self.recover_at < self.effective_at:
            raise ValueError(f"事件 {self.event_id} 的恢复时刻早于生效时刻")

    def matches(self, ev: Evidence) -> bool:
        return (
            (self.publisher is None or self.publisher == ev.publisher)
            and (self.source_group is None or self.source_group == ev.source_group)
            and (self.evidence_class is None or self.evidence_class == ev.base_level)
            and (self.object_id is None or self.object_id == ev.object_id)
        )


@dataclass(frozen=True)
class Guarantee:
    """单用途担保：只能为指定对象补上其明确担保的级别差额。"""

    guarantee_id: str
    object_id: str
    cover_gap: int                     # 明确担保可补的级别差额，1..3
    registered_at: int
    expires_at: Optional[int] = None  # None 长期有效；否则查询时刻 >= 此值即失效（开区间）

    def __post_init__(self) -> None:
        if not self.guarantee_id:
            raise ValueError("担保编号不能为空")
        if not 1 <= self.cover_gap <= MAX_LEVEL:
            raise ValueError(f"担保 {self.guarantee_id} 的可补差额必须位于 1..3")
        if self.expires_at is not None and self.expires_at < self.registered_at:
            raise ValueError(f"担保 {self.guarantee_id} 的失效时刻早于登记时刻")
