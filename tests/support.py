"""测试共用的夹具与构造助手。

测试在独立目录式内存资料上构建服务；合成数据的装载仍走
:func:`textbook_plan.load_catalog`，与本地运行契约保持一致。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from textbook_plan import (  # noqa: E402
    Draft,
    House,
    PlanHandoffService,
    Proposal,
    Unit,
    load_catalog,
)

DATA = ROOT / "data"


def build_service(catalog_id: str = "cat-2026", clock=None) -> PlanHandoffService:
    ticks = iter(range(1, 10_000))
    service = PlanHandoffService(
        clock=clock or (lambda: f"2026-11-26T00:{next(ticks):02d}:00+00:00")
    )
    load_catalog(service, DATA, catalog_id)
    return service


def synthetic_service() -> PlanHandoffService:
    """构造一套可控的小目录，专门覆盖改派影响的三种分类与部分替换。

    单元：

    * ``base``（必修、排他）：基础卷 ``b-v1`` / ``b-v2`` 两版；
    * ``locked``（必修、排他）：下游分册 ``lock-r1`` 锁定，只接受 ``b-v1``；
    * ``flex``（必修、排他）：下游分册 ``flex-r1`` 未锁定，两版都可接受；
    * ``joint``（允许协作）：联合卷 ``joint-r1``，由两家共同承诺。
    """

    service = PlanHandoffService(clock=lambda: "2026-11-26T00:00:00+00:00")
    units = [
        Unit("base", "voc", True, False, "共用基础"),
        Unit("locked", "voc", True, False, "锁定分册"),
        Unit("flex", "voc", True, False, "弹性分册"),
        Unit("joint", "voc", False, True, "联合拓展"),
    ]
    houses = [
        House("h-one", ("voc",), ("base", "locked", "flex", "joint")),
        House("h-two", ("voc",), ("base", "locked", "flex", "joint")),
        House("h-three", ("voc",), ("base", "joint")),
    ]
    drafts = [
        Draft("b-v1", "base", "1", (), ()),
        Draft("b-v2", "base", "2", (), ()),
        Draft(
            "lock-r1",
            "locked",
            "1",
            ("b-v1",),
            ("h-one",),
        ),
        Draft(
            "flex-r1",
            "flex",
            "1",
            ("b-v1", "b-v2"),
            ("h-one",),
        ),
        Draft(
            "joint-r1",
            "joint",
            "1",
            ("b-v1",),
            ("h-one", "h-two"),
        ),
    ]
    proposals = [
        # 第一轮只走 b-v1 一条线；b-v2 是后续改派时的替代版，互斥不并批。
        Proposal(
            "p-one",
            "h-one",
            ("b-v1", "lock-r1", "flex-r1", "joint-r1"),
            "2026-12-20",
            True,
        ),
        # h-two 通过自己的同稿号提案，对联合卷 joint-r1 给出共同承诺。
        Proposal(
            "p-two-joint",
            "h-two",
            ("joint-r1",),
            "2026-12-21",
            True,
        ),
        # 改派轮次使用的替代提案：h-two 接手 b-v2 与弹性分册。
        Proposal(
            "p-two-base",
            "h-two",
            ("b-v2", "flex-r1"),
            "2026-12-21",
            True,
        ),
        Proposal("p-three", "h-three", ("b-v1",), "2026-12-22", True),
    ]
    service.publish_catalog(
        "synthetic",
        units=units,
        houses=houses,
        drafts=drafts,
        proposals=proposals,
    )
    return service
