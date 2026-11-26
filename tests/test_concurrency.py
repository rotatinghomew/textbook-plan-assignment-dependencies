"""并发与乱序：命令幂等、交样与解除并发、审核撤回先到、账本可重放。"""

import unittest

from textbook_plan import ReviewState, UndertakingState

from support import build_service


class ConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.service = build_service()
        self.service.open_round("cat-2026", "r1", "voc")
        for pid in ("prop-a", "prop-b", "prop-c", "prop-d"):
            self.service.submit_proposal("cat-2026", "r1", pid)
        self.service.confirm(
            "cat-2026", "r1", ["prop-a", "prop-b", "prop-c"]
        )

    def test_duplicate_command_returns_first_receipt_without_new_event(self):
        before = len(self.service.history("cat-2026"))
        first = self.service.submit_sample(
            "cat-2026", "sample-a", command_id="cmd-sample-a"
        )
        second = self.service.submit_sample(
            "cat-2026", "sample-a", command_id="cmd-sample-a"
        )
        after = len(self.service.history("cat-2026"))
        self.assertEqual(first, second)
        self.assertEqual(after - before, 1)

    def test_sample_and_release_concurrent_keeps_material_once(self):
        # 解除先落账，交样后到：资料留痕，范围不被重复占用。
        self.service.release_undertaking(
            "cat-2026", "found-r1", "单位交不出后续样稿", command_id="rel-1"
        )
        receipt = self.service.submit_sample(
            "cat-2026", "sample-a", command_id="smp-1"
        )
        self.assertFalse(receipt.accepted)

        # 同一交样命令再投递一次，仍然只有一条样稿事件。
        sample_events = self.service.history(
            "cat-2026", {"sample_submitted"}
        )
        self.service.submit_sample(
            "cat-2026", "sample-a", command_id="smp-1"
        )
        self.assertEqual(
            len(self.service.history("cat-2026", {"sample_submitted"})),
            len(sample_events),
        )
        state = self.service._catalogs["cat-2026"]
        self.assertIs(
            state.undertakings[("r1", "found-r1")].state,
            UndertakingState.RELEASED,
        )

    def test_review_withdrawal_arriving_first_is_idempotent(self):
        self.service.submit_sample("cat-2026", "sample-a")
        self.service.record_review(
            "cat-2026", "found-r1", ["u01"], command_id="rev-1"
        )
        withdrawn = self.service.withdraw_review(
            "cat-2026", "found-r1", command_id="wd-1"
        )
        self.assertIs(withdrawn.review_state, ReviewState.WITHDRAWN)
        # 撤回命令重放不改变状态，也不新增事件。
        events_before = len(self.service.history("cat-2026"))
        again = self.service.withdraw_review(
            "cat-2026", "found-r1", command_id="wd-1"
        )
        self.assertIs(again.review_state, ReviewState.WITHDRAWN)
        self.assertEqual(
            len(self.service.history("cat-2026")), events_before
        )

    def test_ledger_replays_in_sequence_and_describes_evolution(self):
        self.service.submit_sample("cat-2026", "sample-a")
        events = self.service.history("cat-2026")
        seen = []
        self.service.ledger.replay(lambda event: seen.append(event.seq))
        self.assertEqual(seen, [event.seq for event in events])
        self.assertEqual(seen, sorted(seen))
        self.assertTrue(all(event.ts for event in events))

    def test_repeated_advance_is_idempotent(self):
        self.service.submit_sample("cat-2026", "sample-a")
        self.service.record_review("cat-2026", "found-r1", ["u01"])
        first = self.service.advance(
            "cat-2026", "found-r1", command_id="adv-1"
        )
        second = self.service.advance(
            "cat-2026", "found-r1", command_id="adv-1"
        )
        self.assertIs(first["undertaking"], second["undertaking"])
        advance_events = self.service.history("cat-2026", {"stage_advanced"})
        self.assertEqual(len(advance_events), 1)


if __name__ == "__main__":
    unittest.main()
