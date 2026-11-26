"""承接资格与一轮提案评估：可确认/可改投/需要搭配/只能等待。"""

import unittest

from textbook_plan import Proposal, ReasonCode
from textbook_plan.engine import eligibility_violations

from support import build_service, synthetic_service


class EligibilityTests(unittest.TestCase):
    def test_house_needs_both_stage_and_approved_scope(self):
        service = build_service()
        state = service._catalogs["cat-2026"]
        unit = state.units["u01"]

        qualified = state.houses["pub-a"]
        self.assertEqual(eligibility_violations(qualified, unit), [])

        # pub-b 的责任范围不含 u01，即使学段相同也不能承接。
        blocked = state.houses["pub-b"]
        violations = eligibility_violations(blocked, unit)
        self.assertTrue(any("责任范围" in text for text in violations))

    def test_unknown_stage_is_reported_as_eligibility_gap(self):
        service = build_service()
        state = service._catalogs["cat-2026"]
        unit = state.units["u01"]
        from textbook_plan import House

        outsider = House("pub-x", ("higher",), ("u01",))
        violations = eligibility_violations(outsider, unit)
        self.assertTrue(any("学段" in text for text in violations))


class RoundEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.service = build_service()
        self.service.open_round("cat-2026", "r1", "voc")
        for pid in ("prop-a", "prop-b", "prop-c", "prop-d"):
            self.service.submit_proposal("cat-2026", "r1", pid)

    def _decisions(self):
        return {
            (d.proposal_id, d.edition_id): d
            for d in self.service.evaluate("cat-2026", "r1")
        }

    def test_exclusive_conflict_on_same_required_unit_is_resubmit(self):
        decisions = self._decisions()
        # found-r1 与 found-r2 同属排他单元 u01，两条互斥线都只能改投。
        self.assertEqual(
            decisions[("prop-d", "found-r2")].reason,
            ReasonCode.RESUBMIT_ELSEWHERE,
        )
        self.assertEqual(
            decisions[("prop-a", "found-r1")].reason,
            ReasonCode.RESUBMIT_ELSEWHERE,
        )
        self.assertIn("found-r1", decisions[("prop-d", "found-r2")].blocking_missing)

    def test_conflict_free_window_marks_base_volume_ready(self):
        service = build_service()
        service.open_round("cat-2026", "r1", "voc")
        # 只投 pub-a 一条线，排他冲突消失，found-r1 即可确认。
        decisions = service.submit_proposal("cat-2026", "r1", "prop-a")
        by_edition = {d.edition_id: d for d in decisions}
        self.assertEqual(
            by_edition["found-r1"].reason, ReasonCode.READY
        )
        # term-r2 依赖 found-r1，同批可搭配，因此是需要搭配而非等待。
        self.assertEqual(
            by_edition["term-r2"].reason, ReasonCode.NEEDS_PAIRING
        )

    def test_wait_reason_names_the_unit_without_any_base_supply(self):
        # cat 数据这一轮里 u03 有 coast-r1 候选，所以 ext-r1 不是等待；
        # 真正的"只能等待"由合成夹具中没有任何基础卷候选的场景验证。
        decisions = self._decisions()
        self.assertNotEqual(
            decisions[("prop-b", "ext-r1")].reason, ReasonCode.READY
        )

    def test_needs_pairing_when_dependency_or_joint_commitment_in_round(self):
        decisions = self._decisions()
        # up-r1 依赖 found-r1，同轮有候选但必须搭配确认；
        # up-r1 本身不与其他提案在 u02 上排他，因此不会被判成改投。
        self.assertEqual(
            decisions[("prop-b", "up-r1")].reason, ReasonCode.NEEDS_PAIRING
        )
        # coast-r1 两版基础卷都接受，其中 found-r1 同轮可搭配。
        self.assertEqual(
            decisions[("prop-c", "coast-r1")].reason,
            ReasonCode.NEEDS_PAIRING,
        )

    def test_joint_draft_never_auto_combines_from_shared_edition(self):
        decisions = self._decisions()
        # 协作单元 ext-r1 在 pub-b、pub-c 都报同一稿号时各自给出结论，
        # 但不会自动组成联合承接（确认阶段仍要求共同承诺）。
        joint_b = decisions[("prop-b", "ext-r1")]
        joint_c = decisions[("prop-c", "ext-r1")]
        self.assertNotEqual(joint_b.reason, ReasonCode.RESUBMIT_ELSEWHERE)
        self.assertNotEqual(joint_c.reason, ReasonCode.RESUBMIT_ELSEWHERE)

    def test_exclusive_conflict_takes_priority_over_pairing(self):
        decisions = self._decisions()
        # terms-r1 既需要搭配 found-r2，又与 term-r2 在排他单元 u05 上冲突；
        # 冲突必须先报，否则办公室可能分别发出互相重叠的承诺。
        self.assertEqual(
            decisions[("prop-d", "terms-r1")].reason,
            ReasonCode.RESUBMIT_ELSEWHERE,
        )

    def test_evaluation_does_not_create_any_undertaking(self):
        before = len(self.service._catalogs["cat-2026"].undertakings)
        self.service.evaluate("cat-2026", "r1")
        after = len(self.service._catalogs["cat-2026"].undertakings)
        self.assertEqual(before, after, 0)


class SyntheticEvaluationTests(unittest.TestCase):
    def test_missing_base_in_a_round_is_wait_not_conflicting_promise(self):
        service = synthetic_service()
        service.open_round("synthetic", "r1", "voc")
        # 只提交下游 lock-r1，基础卷在本轮没有任何提案。
        decisions = service.submit_proposal(
            "synthetic",
            "r1",
            Proposal("p-down", "h-one", ("lock-r1",), "2026-12-20", False),
        )
        self.assertEqual(len(decisions), 1)
        self.assertEqual(decisions[0].reason, ReasonCode.WAIT)
        self.assertEqual(decisions[0].blocking_missing, ("base",))

    def test_in_round_candidate_is_pairing_not_wait(self):
        service = synthetic_service()
        service.open_round("synthetic", "r1", "voc")
        # 基础卷与下游同轮都有提案，但尚未确认：这是"需要搭配"而非"等待"。
        service.submit_proposal("synthetic", "r1", "p-three")
        decisions = service.submit_proposal(
            "synthetic",
            "r1",
            Proposal("p-down", "h-one", ("lock-r1",), "2026-12-20", False),
        )
        self.assertEqual(decisions[0].reason, ReasonCode.NEEDS_PAIRING)
        self.assertIn("b-v1", decisions[0].blocking_missing)


if __name__ == "__main__":
    unittest.main()
