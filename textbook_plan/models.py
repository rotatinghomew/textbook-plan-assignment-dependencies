"""领域模型：课程单元、出版方、卷册、提案、样稿、承接、结论与事件。

这些 dataclass 是服务在内存中的工作对象；持久化由追加式事件账本承担，
输入资料则由 :mod:`textbook_plan.loader` 装载成同样的对象。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .enums import ImpactKind, ReasonCode, ReviewState, UndertakingState


@dataclass(frozen=True)
class Unit:
    """办公室发布的课程单元（必修知识单元或协作拓展单元）。"""

    id: str
    stage: str
    required: bool
    allows_collaboration: bool
    title: str


@dataclass(frozen=True)
class House:
    """编写/出版单位；适用学段与已批准的责任范围决定其承接资格。"""

    id: str
    stages: tuple[str, ...]
    approved: tuple[str, ...]


@dataclass(frozen=True)
class Draft:
    """一部书稿（共用基础卷或地方实践分册）的某一版次。

    ``accepted_base`` 是该单位声明可以引用的基础卷版次；
    ``collaborators`` 是与该版次绑定的共同承诺单位。
    """

    id: str
    unit: str
    version: str
    accepted_base: tuple[str, ...]
    collaborators: tuple[str, ...]


@dataclass(frozen=True)
class Proposal:
    """编写单位提交的一轮承接组合。"""

    id: str
    lead: str
    offers: tuple[str, ...]
    preferred_due: Optional[str]
    partial_replacement: bool


@dataclass(frozen=True)
class Sample:
    """样稿交稿凭证；``units_covered`` 为空只证明交稿，不证明有效覆盖。"""

    id: str
    edition: str
    submitted: str
    units_covered: tuple[str, ...]
    digest: str


@dataclass(frozen=True)
class Round:
    """办公室开放的一轮立项/补选窗口。"""

    id: str
    stage: str
    opened_at: str
    closed: bool = False


@dataclass
class Undertaking:
    """一份已经确认的承接承诺（立项）。

    承接的身份是 ``(round_id, edition_id)``：同一卷版次在不同轮次可以
    重新立项，但同一轮内排他单元只能有一份有效承接。
    """

    round_id: str
    edition_id: str
    unit_id: str
    lead_house: str
    houses: tuple[str, ...]
    due: Optional[str]
    base_editions: tuple[str, ...] = ()
    state: UndertakingState = UndertakingState.CONFIRMED
    sample_id: Optional[str] = None
    on_time: bool = False
    review_state: ReviewState = ReviewState.PENDING
    effective_coverage: tuple[str, ...] = ()
    locked_references: bool = True
    advanced: bool = False

    @property
    def key(self) -> tuple[str, str]:
        return self.round_id, self.edition_id

    @property
    def is_active(self) -> bool:
        """是否仍占用建设范围（解除/撤回/不能兼容后不再占用）。"""
        return self.state not in (
            UndertakingState.RELEASED,
            UndertakingState.WITHDRAWN,
        )


@dataclass(frozen=True)
class Decision:
    """单部卷册提案的评估结论。"""

    proposal_id: str
    edition_id: str
    unit_id: str
    reason: ReasonCode
    detail: str
    blocking_missing: tuple[str, ...] = field(default_factory=tuple)
    """当需要搭配或等待时，真正欠缺的卷册/单元标识（不发互相冲突的承诺）。"""


@dataclass(frozen=True)
class Impact:
    """基础卷改派对一条已锁定跨册引用的下游安排的判定。"""

    downstream_edition: str
    downstream_unit: str
    downstream_house: str
    kind: ImpactKind
    detail: str


@dataclass(frozen=True)
class Event:
    """追加式账本中的一条不可变交接记录。"""

    seq: int
    ts: str
    command_id: str
    kind: str
    catalog_id: str
    payload: dict
