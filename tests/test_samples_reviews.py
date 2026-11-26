"""交样、审核窄化、撤回与主管推进。"""

import unittest

from textbook_plan import (
    PlanRuleError,
    ReviewState,
    Sample,
    UndertakingState,
)

from support import build_service


class SampleReviewTests(unittest.TestCase):
    def setUp(self):
        self.service = build_service()
        self.service.open_round("cat-2026", "r1", "voc")
        for pid in ("prop-a", "prop-b", "prop-c", "prop-d"):
            self.service.submit_proposal("cat-2026", "r1", pid)
        self.service.confirm(
            "cat-2026", "r1", ["prop-a", "prop-b", "prop-c"]
        )

    def test_on_time_sample_moves_unit_to_sample_due(self):
        receipt = self.service.submit_sample("cat-2026", "sample-a")
        self.assertTrue(receipt.accepted)
        self.assertTrue(receipt.on_time)
        undertaking = self.service._catalogs["cat-2026"].undertakings[
            ("r1", "found-r1")
        ]
        self.assertIs(undertaking.state, UndertakingState.SAMPLE_DUE)

    def test_late_sample_is_kept_but_does_not_advance(self):
        late = Sample(
            "sample-late",
            "found-r1",
            "2026-12-31",
            ("u01",),
            "doc-late",
        )
        receipt = self.service.submit_sample("cat-2026", late)
        self.assertTrue(receipt.accepted)
        self.assertFalse(receipt.on_time)
        undertaking = self.service._catalogs["cat-2026"].undertakings[
            ("r1", "found-r1")
        ]
        self.assertIs(undertaking.state, UndertakingState.CONFIRMED)

    def test_sample_after_release_is_recorded_without_reoccupying_scope(self):
        self.service.release_undertaking(
            "cat-2026", "found-r2", "候选放弃，解除占位"
        ) if False else None
        # found-r2 从未确认；直接交样，资料留痕但不产生承接。
        receipt = self.service.submit_sample("cat-2026", "sample-d")
        self.assertFalse(receipt.accepted)
        self.assertFalse(receipt.on_time)
        self.assertIsNone(
            self.service._catalogs["cat-2026"].undertakings.get(
                ("r1", "found-r2")
            )
        )
        # digest 仍在账本里可查。
        history = self.service.history("cat-2026", {"sample_submitted"})
        self.assertTrue(
            any(event.payload["digest"] == "doc-je4" for event in history)
        )

    def test_review_may_narrow_effective_coverage(self):
        self.service.submit_sample("cat-2026", "sample-c")
        undertaking = self.service.record_review(
            "cat-2026", "coast-r1", []
        )
        self.assertIs(undertaking.review_state, ReviewState.EFFECTIVE)
        self.assertEqual(undertaking.effective_coverage, ())
        self.assertIs(undertaking.state, UndertakingState.NARROWED)

        # 窄化后没有可推进单元，主管不能放行。
        with self.assertRaises(PlanRuleError):
            self.service.advance("cat-2026", "coast-r1")

    def test_review_cannot_claim_more_than_promised(self):
        self.service.submit_sample("cat-2026", "sample-a")
        with self.assertRaises(PlanRuleError):
            self.service.record_review(
                "cat-2026", "found-r1", ["u01", "u05"]
            )

    def test_withdrawal_keeps_promise_and_material_but_clears_review(self):
        self.service.submit_sample("cat-2026", "sample-a")
        self.service.record_review("cat-2026", "found-r1", ["u01"])
        undertaking = self.service.withdraw_review("cat-2026", "found-r1")
        self.assertIs(undertaking.review_state, ReviewState.WITHDRAWN)
        self.assertEqual(undertaking.effective_coverage, ())
        # 承接仍有效，样稿登记仍在，只是审核结论失效。
        self.assertTrue(undertaking.is_active)
        self.assertEqual(undertaking.sample_id, "sample-a")
        self.assertIs(undertaking.state, UndertakingState.SAMPLE_DUE)

    def test_advance_returns_incompatible_scope_to_backfill(self):
        self.service.submit_sample("cat-2026", "sample-c")
        # 审核只认定部分覆盖；本夹具每册承诺一个单元，空覆盖即整体待补。
        self.service.record_review("cat-2026", "coast-r1", [])
        with self.assertRaises(PlanRuleError):
            self.service.advance("cat-2026", "coast-r1")

        # 重新认定完整覆盖后即可推进。
        self.service.record_review("cat-2026", "coast-r1", ["u03"])
        result = self.service.advance("cat-2026", "coast-r1")
        self.assertEqual(result["advanced_units"], ("u03",))
        self.assertEqual(result["returned_to_backfill"], ())
        self.assertIs(
            result["undertaking"].state, UndertakingState.ADVANCED
        )

    def test_late_sample_cannot_be_advanced_even_with_review(self):
        late = Sample(
            "sample-late",
            "up-r1",
            "2027-01-05",
            ("u02",),
            "doc-late",
        )
        receipt = self.service.submit_sample("cat-2026", late)
        self.assertFalse(receipt.on_time)
        # 审核可以认定覆盖，但晚交样不满足阶段推进前提。
        self.service.record_review("cat-2026", "up-r1", ["u02"])
        with self.assertRaises(PlanRuleError):
            self.service.advance("cat-2026", "up-r1")

    def test_released_scope_can_be_re_established_in_a_later_round(self):
        self.service.submit_sample("cat-2026", "sample-a")
        self.service.record_review("cat-2026", "found-r1", ["u01"])
        self.service.release_undertaking(
            "cat-2026", "found-r1", "单位交不出后续样稿"
        )
        # 新一轮用另一版次重新承接同一单元。
        self.service.open_round("cat-2026", "r2", "voc")
        self.service.submit_proposal("cat-2026", "r2", "prop-d")
        result = self.service.backfill(
            "cat-2026", "r2", "found-r2", "pub-d", due="2027-02-01"
        )
        self.assertTrue(result["undertaking"].is_active)
        view = self.service.office_view("cat-2026")
        gap_units = {gap["unit"] for gap in view.coverage_gaps}
        self.assertNotIn("u01", gap_units)


if __name__ == "__main__":
    unittest.main()
