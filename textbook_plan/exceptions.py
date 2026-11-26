"""计划交接服务的规则异常。

所有因业务规则不满足而拒绝的动作都继承 :class:`PlanRuleError`，
调用方可以统一捕获，也可以按子类区分场景。
"""


class PlanRuleError(Exception):
    """交接规则不允许该动作时抛出的基类。"""


class UnknownRecordError(PlanRuleError):
    """引用了目录、轮次、单元、卷册或承接中不存在的标识。"""


class ReferenceUnknownError(PlanRuleError):
    """卷册声明的基础卷、合作方或审核覆盖单元在资料中无法解析。"""


class AlreadyConfirmedError(PlanRuleError):
    """排他承接已经确认且未按规定解除，后补候选不能取代它。"""


class ConflictingCommitmentError(PlanRuleError):
    """一组相互依赖的承接不能同时成立，或排他范围发生重叠。"""


class ScopeNotHeldError(PlanRuleError):
    """编写单位对该卷册/单元没有有效承接，却试图推进或引用它。"""
