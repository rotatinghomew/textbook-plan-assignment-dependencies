"""教材建设单元的承接与依赖改派——可执行的计划交接服务。

模块对外暴露的主要入口：

* :class:`PlanHandoffService`：计划管理办公室、编写单位与审核组共用的服务门面；
* :func:`load_bundle`：从 ``data/`` 风格的 JSON 资料装载一个课程目录；
* :class:`Decision` / :class:`Undertaking` / :class:`Impact`：评估结论、承接与改派影响；
* 枚举：:class:`UndertakingState`、:class:`ReasonCode`、:class:`ImpactKind`、
  :class:`ReviewState`。

服务以追加式事件账本记录每一次交接动作，并发或重放场景下依据
``command_id`` 去重，资料（样稿、审核）与承诺（承接）各自留痕、互不重复占用。
"""

from .enums import ImpactKind, ReasonCode, ReviewState, UndertakingState
from .exceptions import (
    AlreadyConfirmedError,
    ConflictingCommitmentError,
    PlanRuleError,
    ReferenceUnknownError,
    ScopeNotHeldError,
    UnknownRecordError,
)
from .loader import load_bundle, load_catalog
from .models import (
    Decision,
    Draft,
    Event,
    House,
    Impact,
    Proposal,
    Round,
    Sample,
    Unit,
    Undertaking,
)
from .service import PlanHandoffService

__all__ = [
    "PlanHandoffService",
    "load_bundle",
    "load_catalog",
    "Unit",
    "House",
    "Draft",
    "Proposal",
    "Sample",
    "Round",
    "Undertaking",
    "Decision",
    "Impact",
    "Event",
    "UndertakingState",
    "ReasonCode",
    "ImpactKind",
    "ReviewState",
    "PlanRuleError",
    "AlreadyConfirmedError",
    "ConflictingCommitmentError",
    "ReferenceUnknownError",
    "ScopeNotHeldError",
    "UnknownRecordError",
]
