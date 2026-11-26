"""领域枚举：承接状态、评审理由、改派影响与审核状态。"""

from enum import Enum


class UndertakingState(str, Enum):
    """承接（立项）的生命周期状态。"""

    CONFIRMED = "confirmed"          # 已确认，等待交样
    SAMPLE_DUE = "sample_due"        # 样稿已按时交，等待审核
    ADVANCED = "advanced"            # 主管批准，进入下一阶段
    NARROWED = "narrowed"            # 审核认定有效覆盖窄于承诺
    RELEASED = "released"            # 已按规定解除，建设范围回到待补
    WITHDRAWN = "withdrawn"          # 审核撤回，承诺留痕但不再占用范围


class ReasonCode(str, Enum):
    """评估一个卷册提案时给出的处置理由。"""

    READY = "ready"                  # 同轮可确认
    RESUBMIT_ELSEWHERE = "resubmit_elsewhere"  # 可改投：资格/排他不允许，换组合或单位
    NEEDS_PAIRING = "needs_pairing"  # 需要搭配：依赖或联合承诺须同轮一并成立
    WAIT = "wait"                    # 只能等待：依赖卷本轮无人可提供


class ImpactKind(str, Enum):
    """基础卷改派后，对已锁定跨册引用的下游安排的影响分类。"""

    CONTINUE = "continue"            # 原安排继续，引用仍可兼容
    PENDING_CHANGE = "pending_change"  # 待更改：需修订引用版次后才能继续
    INCOMPATIBLE = "incompatible"    # 不能如期兼容，放回待补计划


class ReviewState(str, Enum):
    """样稿审核结论的状态。"""

    PENDING = "pending"
    EFFECTIVE = "effective"
    WITHDRAWN = "withdrawn"
