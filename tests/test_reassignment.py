"""解除与补选改派：继续、待更改、不能如期兼容，以及部分替换。"""

import unittest

from textbook_plan import (
    AlreadyConfirmedError,
    ConflictingCommitmentError,
    ImpactKind,
    PlanRuleError,
    ScopeNotHeldError,
    UndertakingState,
)

from support import synthetic_service


class ReassignmentImpactTests(unittest.TestCase):
    def setUp(self):
        self.service = synthetic_service()
        self.service.open_round("synthetic", "r1", "voc")
        self.service.submit_proposal("synthetic", "r1", "p-one")
        self.service.submit_proposal("synthetic", "r1", "p-two-joint")
        # 第一轮由 h-one 线承接基础卷 b-v1 及其下游，h-two 完成联合承诺。
        self.service.confirm(
            "synthetic", "r1", ["p-one", "p-two-joint"]
        )
        state = self.service._catalogs["synthetic"]
        # flex-r1 声明两版都接受，但承接时模拟"未锁定跨册引用"。
        state.undertakings[("r1", "flex-r1")].locked_references = False

    def test_backfill_classifies_each_locked_arrangement(self):
        self.service.release_undertaking(
            "synthetic", "b-v1", "基础卷主编无法继续"
        )
        self.service.open_round("synthetic", "r2", "voc")
        result = self.service.backfill(
            "synthetic", "r2", "b-v2", "h-two", due="2027-01-10"
        )
        kinds = {
            impact.downstream_edition: impact.kind
            for impact in result["impacts"]
        }
        # lock-r1 只接受 b-v1 且锁定引用 -> 不能如期兼容。
        self.assertIs(kinds["lock-r1"], ImpactKind.INCOMPATIBLE)
        # flex-r1 未锁定且接受新版 -> 安排继续。
        self.assertIs(kinds["flex-r1"], ImpactKind.CONTINUE)
        # joint-r1 只接受 b-v1，同样不能兼容。
        self.assertIs(kinds["joint-r1"], ImpactKind.INCOMPATIBLE)

        state = self.service._catalogs["synthetic"]
        self.assertIs(
            state.undertakings[("r1", "lock-r1")].state,
            UndertakingState.RELEASED,
        )
        # 新承接自身有效。
        new_holder = state.undertakings[("r2", "b-v2")]
        self.assertTrue(new_holder.is_active)
        self.assertEqual(new_holder.lead_house, "h-two")

    def test_pending_change_when_another_accepted_edition_still_valid(self):
        from textbook_plan import Draft

        state = self.service._catalogs["synthetic"]
        state.drafts["b-v3"] = Draft("b-v3", "base", "3", (), ())
        state.drafts["b-vx"] = Draft("b-vx", "base", "9", (), ())
        # lock-r1 接受 b-v1 或 b-v3；改派目标 b-vx 不在名单中。
        state.drafts["lock-r1"] = Draft(
            "lock-r1", "locked", "2", ("b-v1", "b-v3"), ("h-one",)
        )
        self.service.release_undertaking(
            "synthetic", "b-v1", "基础卷版本升级"
        )
        self.service.open_round("synthetic", "r2", "voc")
        # 先让名单内的 b-v3 成为有效承接。
        self.service.backfill("synthetic", "r2", "b-v3", "h-three")

        # 再引入一个 lock-r1 不接受的新版 b-vx（模拟另一条供给线切换）。
        self.service.open_round("synthetic", "r3", "voc")
        self.service.release_undertaking("synthetic", "b-v3", "供给线调整")
        result = self.service.backfill(
            "synthetic", "r3", "b-vx", "h-three"
        )
        kinds = {
            impact.downstream_edition: impact.kind
            for impact in result["impacts"]
        }
        # 名单内已无有效承接 -> 不能如期兼容。
        self.assertIs(kinds["lock-r1"], ImpactKind.INCOMPATIBLE)

    def test_pending_change_keeps_undertaking_active_for_reference_amend(self):
        from textbook_plan import Draft

        state = self.service._catalogs["synthetic"]
        state.drafts["b-v3"] = Draft("b-v3", "base", "3", (), ())
        # lock-r1 接受 b-v1 与 b-v3；让 b-v3 与 b-v1 并行有效，
        # 改派一个不在名单的新版时，名单内 b-v3 仍有效 -> 待更改。
        state.drafts["lock-r1"] = Draft(
            "lock-r1", "locked", "2", ("b-v1", "b-v3"), ("h-one",)
        )
        # b-v3 直接以独立承接立项（与 b-v1 同单元互斥，因此先解除 b-v1 之外，
        # 这里改用协作语义：把 base 临时设为允许协作以并行持有两版）。
        state.units["base"] = type(state.units["base"])(
            "base", "voc", True, True, "共用基础"
        )
        self.service.open_round("synthetic", "r2", "voc")
        self.service.backfill("synthetic", "r2", "b-v3", "h-three")
        self.assertTrue(
            state.undertakings[("r2", "b-v3")].is_active
        )

        self.service.open_round("synthetic", "r3", "voc")
        state.drafts["b-vx"] = Draft("b-vx", "base", "9", (), ())
        result = self.service.backfill(
            "synthetic", "r3", "b-vx", "h-three"
        )
        kinds = {
            impact.downstream_edition: impact.kind
            for impact in result["impacts"]
        }
        self.assertIs(kinds["lock-r1"], ImpactKind.PENDING_CHANGE)
        # 待更改不解除承接，修订引用后即可继续。
        self.assertTrue(state.undertakings[("r1", "lock-r1")].is_active)
        amended = self.service.amend_reference(
            "synthetic", "lock-r1", "b-v3", accept_new_version=False
        )
        self.assertIn("b-v3", amended.base_editions)

    def test_backfill_requires_released_holder_first(self):
        with self.assertRaises(AlreadyConfirmedError):
            self.service.backfill(
                "synthetic", "r1", "b-v2", "h-two"
            )

    def test_backfill_with_unclosed_dependency_reports_real_gap(self):
        service = synthetic_service()
        service.open_round("synthetic", "r1", "voc")
        # 没有任何基础卷承接时直接补选下游，必须报出真正欠缺的 base。
        with self.assertRaises(ConflictingCommitmentError) as caught:
            service.backfill("synthetic", "r1", "lock-r1", "h-one")
        self.assertIn("base", str(caught.exception))

    def test_amend_reference_switches_locked_edition(self):
        self.service.release_undertaking(
            "synthetic", "b-v1", "基础卷主编无法继续"
        )
        self.service.open_round("synthetic", "r2", "voc")
        result = self.service.backfill(
            "synthetic", "r2", "b-v2", "h-two", due="2027-01-10"
        )
        # flex-r1 未锁定，可显式声明接受新版；随后引用版次可被查到。
        undertaking = self.service.amend_reference(
            "synthetic", "flex-r1", "b-v2", accept_new_version=True
        )
        self.assertIn("b-v2", undertaking.base_editions)

        # lock-r1 不接受 b-v2，对一份已因不兼容而解除的承接不能再修订；
        # 这类卷册已经回到待补计划，须重新立项而不是原地改引用。
        with self.assertRaises(ScopeNotHeldError):
            self.service.amend_reference(
                "synthetic", "lock-r1", "b-v2", accept_new_version=False
            )
        self.assertTrue(result["impacts"])

    def test_partial_replacement_keeps_non_accepting_collaborators_out(self):
        # joint-r1 联合承接 h-one+h-two；h-two 不接受变更。
        undertaking = self.service.partial_replacement(
            "synthetic",
            "joint-r1",
            replacement_house="h-three",
            accepting_houses=["h-one"],
        )
        self.assertEqual(undertaking.lead_house, "h-three")
        self.assertNotIn("h-two", undertaking.houses)
        # 结构性合作名单没有被服务改写，不接受者不会变成别册共著单位。
        self.assertEqual(
            self.service._catalogs["synthetic"].drafts["joint-r1"].collaborators,
            ("h-one", "h-two"),
        )

    def test_partial_replacement_requires_plan_clause_and_qualification(self):
        from textbook_plan import Proposal

        service = synthetic_service()
        service.open_round("synthetic", "r1", "voc")
        # 一份不允许部分替换的提案。
        service.submit_proposal(
            "synthetic",
            "r1",
            Proposal("p-strict", "h-one", ("b-v1",), "2026-12-20", False),
        )
        service.confirm("synthetic", "r1", ["p-strict"])
        with self.assertRaises(PlanRuleError):
            service.partial_replacement(
                "synthetic", "b-v1", "h-three", ["h-one"]
            )


if __name__ == "__main__":
    unittest.main()
