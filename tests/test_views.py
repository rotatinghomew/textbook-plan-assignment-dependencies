"""编写方与办公室视图：有权继续的单元、引用版次、所欠资料与立项演变。"""

import unittest

from support import build_service


class ViewTests(unittest.TestCase):
    def setUp(self):
        self.service = build_service()
        self.service.open_round("cat-2026", "r1", "voc")
        for pid in ("prop-a", "prop-b", "prop-c", "prop-d"):
            self.service.submit_proposal("cat-2026", "r1", pid)
        self.service.confirm(
            "cat-2026", "r1", ["prop-a", "prop-b", "prop-c"]
        )

    def test_writer_view_lists_owed_materials_and_references(self):
        view = self.service.writer_view("cat-2026", "pub-b")
        editions = {item["edition"] for item in view.can_continue}
        self.assertEqual(editions, {"up-r1", "ext-r1"})
        # 尚未交样时，所欠资料明确到卷册。
        owed_editions = {item["edition"] for item in view.owed_materials}
        self.assertEqual(owed_editions, {"up-r1", "ext-r1"})
        # 引用版次来自承接记录，缺省回退到卷册声明。
        self.assertEqual(
            view.referenced_editions["up-r1"], ["found-r1"]
        )
        self.assertEqual(
            set(view.referenced_editions["ext-r1"]), {"up-r1", "coast-r1"}
        )

    def test_writer_view_tracks_review_gap_as_owed_coverage(self):
        self.service.submit_sample("cat-2026", "sample-c")
        self.service.record_review("cat-2026", "coast-r1", [])
        view = self.service.writer_view("cat-2026", "pub-c")
        missing = {item["missing"] for item in view.owed_materials}
        self.assertIn("coverage", missing)
        # 审核窄化后没有可继续单元。
        coast = next(
            item for item in view.can_continue if item["edition"] == "coast-r1"
        )
        self.assertEqual(coast["units"], ())

    def test_office_view_reports_coverage_gaps_and_backfill_pool(self):
        view = self.service.office_view("cat-2026")
        gap_units = {gap["unit"] for gap in view.coverage_gaps}
        # u04 由联合承接覆盖；u01/u02/u03/u05 均已承接，无必修缺口。
        self.assertNotIn("u01", gap_units)
        self.assertNotIn("u04", gap_units)

        self.service.release_undertaking(
            "cat-2026", "found-r1", "演练解除"
        )
        view = self.service.office_view("cat-2026")
        self.assertIn("u01", {gap["unit"] for gap in view.coverage_gaps})
        pool = {item["edition"] for item in view.backfill_pool}
        self.assertIn("found-r1", pool)

    def test_evolution_explains_how_undertakings_change_across_rounds(self):
        self.service.submit_sample("cat-2026", "sample-a")
        self.service.record_review("cat-2026", "found-r1", ["u01"])
        self.service.release_undertaking(
            "cat-2026", "found-r1", "主编无法继续"
        )
        self.service.open_round("cat-2026", "r2", "voc")
        self.service.submit_proposal("cat-2026", "r2", "prop-d")
        self.service.backfill(
            "cat-2026", "r2", "found-r2", "pub-d", due="2027-01-15"
        )
        view = self.service.office_view("cat-2026")
        summaries = " ".join(item["summary"] for item in view.evolution)
        self.assertIn("确认承接", summaries)
        self.assertIn("解除承接", summaries)
        self.assertIn("补选", summaries)
        # 事件序号严格递增，说明演变轨迹可按时间解释。
        seqs = [item["seq"] for item in view.evolution]
        self.assertEqual(seqs, sorted(seqs))

    def test_multiple_catalogs_operate_independently(self):
        self.service.publish_catalog(
            "cat-2027",
            units=self.service._catalogs["cat-2026"].units.values(),
            houses=self.service._catalogs["cat-2026"].houses.values(),
            drafts=self.service._catalogs["cat-2026"].drafts.values(),
        )
        self.service.open_round("cat-2027", "r1", "voc")
        fresh = self.service.office_view("cat-2027")
        self.assertEqual(fresh.undertakings, [])
        # 旧目录的承接不受新目录操作影响。
        old = self.service.office_view("cat-2026")
        self.assertTrue(old.undertakings)


if __name__ == "__main__":
    unittest.main()
