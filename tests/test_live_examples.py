"""Recheck published business records without the private IST conversation export."""
import json
from pathlib import Path
import re
import unittest

from validation import compare
from workflow import adopt


ROOT = Path(__file__).resolve().parents[1] / "outputs" / "live"


def read(folder, name):
    return json.loads((folder / (name + ".json")).read_text(encoding="utf-8"))


class LiveExamples(unittest.TestCase):
    def test_each_public_record_contains_only_business_evidence_and_rechecks(self):
        folders = [p for p in ROOT.iterdir() if p.is_dir()]
        self.assertTrue(folders)
        for folder in folders:
            with self.subTest(folder=folder.name):
                files = [f for f in folder.iterdir() if f.name != ".DS_Store"]
                self.assertEqual({f.name for f in files}, {"options.json", "B0.json", "B1.json", "checks.json"})
                for path in files:
                    raw = path.read_text(encoding="utf-8")
                    self.assertIsNone(re.search(
                        r'(?i)https?://|authorization|bearer |token|session_id|api_key|tool_call_id|'
                        r'message_id|user_id|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}|'
                        r'(?<![0-9a-f.])[0-9a-f]{12,}', raw))
                data, old, new, checks = [read(folder, key) for key in ("options", "B0", "B1", "checks")]
                self.assertEqual(data["mode"], "ist_live")
                self.assertEqual(data["status"], "awaiting_choice")
                self.assertEqual(old, data["baseline"])
                self.assertEqual(checks["selected"], new["strategy"])
                self.assertFalse(checks["dispatch"])
                self.assertEqual(new, adopt(data, new["strategy"]))
                case = data["case"]
                reports = compare(case, old, data["candidates"], case["event"])
                self.assertEqual(reports, data["evaluation"])
                self.assertTrue(reports["baseline"]["valid"])
                self.assertEqual(new["report"], reports["reports"][new["strategy"]])
                self.assertTrue(new["report"]["valid"])
                self.assertEqual(new["report"]["frozen"], ["WO101-1", "WO102-1"])
                self.assertEqual(checks["B1"], checks["candidates"][new["strategy"]])
                self.assertEqual(list(checks["candidates"]), reports["nondominated"])
                for name, metrics in [("B0", checks["B0"]), *checks["candidates"].items()]:
                    source = reports["baseline"] if name == "B0" else reports["reports"][name]
                    self.assertEqual(metrics, {key: source["metrics"][key] for key in metrics})

    def test_same_conflict_has_distinct_consequences_at_the_human_decision(self):
        left = ROOT / "conflict-protect-recovered"
        right = ROOT / "conflict-urgent-recovered"
        self.assertEqual(read(left, "options"), read(right, "options"))
        for folder, expected in ((left, (60, 0, 1, 90)), (right, (0, 90, 2, 180))):
            metrics = read(folder, "B1")["report"]["metrics"]
            self.assertEqual(tuple(metrics[field] for field in
                                   ("urgent_delay", "original_delay", "change_count", "moved_minutes")), expected)
