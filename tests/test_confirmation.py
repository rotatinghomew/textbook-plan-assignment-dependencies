"""原子确认：资格、排他重叠、联合共同承诺与依赖闭合。"""

import unittest

from textbook_plan import (
    AlreadyConfirmedError,
    ConflictingCommitmentError,
    UndertakingState,
)

from support import build_service, synthetic_service


class ConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.service = build_service()
        self.service.open_round("cat-2026", "r1", "voc")
        for pid in ("prop-a", "prop-b", "prop-c", "prop-d"):
            self.service.submit_proposal("cat-2026", "r1", pid)

    def test_interdependent_batch_is_all_or_nothing(self):
        # 单独确认 prop-b：u01 基础卷与协作共同承诺都不在本批。
        with self.assertRaises(ConflictingCommitmentError) as caught:
            self.service.confirm("cat-2026", "r1", ["prop-b"])
        message = str(caught.exception)
        self.assertIn("欠缺", message)
        self.assertIn("u01", message)
        # 失败后没有任何半套承接落库。
        self.assertEqual(
            self.service._catalogs["cat-2026"].undertakings, {}
        )

    def test_full_consistent_batch_confirms_atomically(self):
        undertakings = self.service.confirm(
            "cat-2026", "r1", ["prop-a", "prop-b", "prop-c"]
        )
        editions = sorted(item.edition_id for item in undertakings)
        self.assertEqual(
            editions,
            sorted(
                ["found-r1", "term-r2", "up-r1", "coast-r1", "ext-r1"]
            ),
        )
        # 联合承接 ext-r1 的共同承诺单位都在承接记录里。
        ext = next(item for item in undertakings if item.edition_id == "ext-r1")
        self.assertEqual(set(ext.houses), {"pub-b", "pub-c"})
        for item in undertakings:
            self.assertIs(item.state, UndertakingState.CONFIRMED)

    def test_exclusive_overlap_rejects_the_whole_batch(self):
        with self.assertRaises(ConflictingCommitmentError):
            self.service.confirm(
                "cat-2026", "r1", ["prop-a", "prop-d"]
            )

    def test_confirmed_holder_cannot_be_replaced_by_later_candidate(self):
        self.service.confirm(
            "cat-2026", "r1", ["prop-a", "prop-b", "prop-c"]
        )
        # prop-d 是合格候选，但 found-r1 的承接已确认且未解除。
        with self.assertRaises(
            (AlreadyConfirmedError, ConflictingCommitmentError)
        ):
            self.service.confirm("cat-2026", "r1", ["prop-d"])

    def test_joint_draft_requires_each_collaborator_commitment(self):
        service = synthetic_service()
        service.open_round("synthetic", "r1", "voc")
        service.submit_proposal("synthetic", "r1", "p-three")
        service.submit_proposal("synthetic", "r1", "p-two-joint")
        # 先用只含基础卷的 p-three 闭合 joint-r1 的依赖。
        service.confirm("synthetic", "r1", ["p-three"])

        service.open_round("synthetic", "r2", "voc")
        service.submit_proposal("synthetic", "r2", "p-one")
        # 依赖已由有效承接满足，但 joint-r1 的合作方 h-two 未在本轮同批承诺。
        with self.assertRaises(ConflictingCommitmentError) as caught:
            service.confirm("synthetic", "r2", ["p-one"])
        self.assertIn("h-two", str(caught.exception))

        # h-two 的共同承诺同批到达后才成立。
        service.submit_proposal("synthetic", "r2", "p-two-joint")
        created = service.confirm(
            "synthetic", "r2", ["p-one", "p-two-joint"]
        )
        joint = next(item for item in created if item.edition_id == "joint-r1")
        self.assertEqual(set(joint.houses), {"h-one", "h-two"})

    def test_same_proposal_id_can_be_resubmitted_in_a_later_round(self):
        self.service.confirm(
            "cat-2026", "r1", ["prop-a", "prop-b", "prop-c"]
        )
        self.service.open_round("cat-2026", "r2", "voc")
        # 编号复用是新一轮投递，不与第一轮的提案记录冲突。
        decisions = self.service.submit_proposal("cat-2026", "r2", "prop-d")
        self.assertTrue(decisions)
        # 但排他单元仍被第一轮承接占用，结论必须是可改投而不是 ready。
        from textbook_plan import ReasonCode

        self.assertTrue(
            all(d.reason is not ReasonCode.READY for d in decisions)
        )


if __name__ == "__main__":
    unittest.main()
