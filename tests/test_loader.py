"""资料装载与引用完整性、依赖环检测。"""

import json
import tempfile
import unittest
from pathlib import Path

from textbook_plan import ReferenceUnknownError, load_bundle
from textbook_plan.loader import Bundle

from support import DATA


class LoaderTests(unittest.TestCase):
    def test_bundle_loads_all_five_sources(self):
        bundle = load_bundle(DATA)
        self.assertIsInstance(bundle, Bundle)
        self.assertTrue(bundle.units and bundle.houses and bundle.drafts)
        self.assertTrue(bundle.proposals and bundle.samples)
        self.assertEqual(
            {draft.id for draft in bundle.drafts},
            {"found-r1", "found-r2", "up-r1", "coast-r1",
             "terms-r1", "term-r2", "ext-r1"},
        )

    def test_dangling_reference_is_rejected(self):
        records = {
            "units": [
                {"id": "u1", "stage": "voc", "required": True,
                 "allows_collaboration": False, "title": "x"}
            ],
            "houses": [
                {"id": "h1", "stages": ["voc"], "approved": ["u1"]}
            ],
            "drafts": [
                {"id": "d1", "unit": "u1", "version": "1",
                 "accepted_base": ["ghost"], "collaborators": ["h1"]}
            ],
            "proposals": [],
            "sample_evidence": [],
        }
        with self.assertRaises(ReferenceUnknownError):
            load_bundle(records)

    def test_dependency_cycle_is_rejected(self):
        records = {
            "units": [
                {"id": "u1", "stage": "voc", "required": True,
                 "allows_collaboration": False, "title": "x"},
                {"id": "u2", "stage": "voc", "required": True,
                 "allows_collaboration": False, "title": "y"},
            ],
            "houses": [
                {"id": "h1", "stages": ["voc"], "approved": ["u1", "u2"]}
            ],
            "drafts": [
                {"id": "d1", "unit": "u1", "version": "1",
                 "accepted_base": ["d2"], "collaborators": ["h1"]},
                {"id": "d2", "unit": "u2", "version": "1",
                 "accepted_base": ["d1"], "collaborators": ["h1"]},
            ],
            "proposals": [],
            "sample_evidence": [],
        }
        with self.assertRaises(ReferenceUnknownError) as caught:
            load_bundle(records)
        self.assertIn("环", str(caught.exception))

    def test_load_from_directory_round_trips_utf8(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("units", "houses", "drafts",
                         "proposals", "sample_evidence"):
                (Path(tmp) / f"{name}.json").write_text(
                    json.dumps(
                        [row for row in json.loads(
                            (DATA / f"{name}.json").read_text(encoding="utf-8")
                        )],
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
            bundle = load_bundle(tmp)
            self.assertEqual(bundle.units[0].title, "沟渠测绘基础")


if __name__ == "__main__":
    unittest.main()
