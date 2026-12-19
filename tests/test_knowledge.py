"""课程文档、规则装载和排程联动的回归测试。"""

import re
import unittest
from pathlib import Path

from knowledge import apply_notice
from scheduler.engine import replan, solve_full
from scheduler.sample import sample_case
from validation import validate


DOCS = Path(__file__).resolve().parents[1] / "knowledge"
NOTICE = (DOCS / "notice.txt").read_text(encoding="utf-8")


class TestKnowledge(unittest.TestCase):
    def test_glossary_edges_and_rule_sources(self):
        rules = (DOCS / "rules.txt").read_text(encoding="utf-8")
        codes = re.findall(r"^(MX-\d{2})　", rules, re.M)
        self.assertEqual(codes, [f"MX-{i:02d}" for i in range(1, 9)])
        lines = (DOCS / "glossary.txt").read_text(encoding="utf-8").splitlines()
        entries = [line.split("｜") for line in lines if line.startswith("T")]
        self.assertEqual(len(entries), 56)
        terms = {code: name for code, name, *_ in entries}
        self.assertEqual(len(terms), 56)
        self.assertEqual(len(set(terms.values())), 56)
        for code, name, definition, link, rule in entries:
            self.assertTrue(definition)
            self.assertIn(rule, codes)
            relation, target = link.split(" → ")
            other, term = target.split()
            self.assertTrue(relation)
            self.assertNotEqual(code, other)
            self.assertEqual(terms[other], term)

    def test_document_changes_real_schedule(self):
        original = sample_case()
        prior = solve_full(original)
        updated, evidence = apply_notice(original, NOTICE)
        self.assertEqual(original, sample_case())
        self.assertEqual(evidence["notice_id"], "MX-N01")
        self.assertEqual(evidence["rule_id"], "MX-08")
        self.assertEqual(evidence["after"], [[0, 420], [480, original["horizon"]]])
        self.assertEqual(evidence["removed_minutes"], 60)
        self.assertIn("D1 15:00", evidence["source"])
        self.assertTrue(validate(original, prior)["valid"])
        self.assertIn("WINDOW", {e["code"] for e in validate(updated, prior)["errors"]})
        base = solve_full(updated)
        self.assertEqual(validate(updated, base)["metrics"]["makespan"], 1020)
        urgent = replan(updated, base, updated["event"], "urgent")
        report = validate(updated, urgent, base)
        self.assertTrue(report["valid"])
        self.assertEqual(report["metrics"]["order_end"]["WO104"], 570)
        self.assertEqual(report["metrics"]["makespan"], 1110)
        updated["machines"][2]["windows"].clear()
        self.assertEqual(evidence["after"][0], [0, 420])

    def test_repeated_notice_only_removes_remaining_time(self):
        case = sample_case()
        case["machines"][2]["windows"] = [[0, 430], [450, 480], [480, 600]]
        changed, evidence = apply_notice(case, NOTICE)
        self.assertEqual(evidence["removed_minutes"], 40)
        self.assertEqual(evidence["after"], [[0, 420], [480, 600]])
        second, repeated = apply_notice(changed, NOTICE)
        self.assertEqual(changed, second)
        self.assertEqual(repeated["removed_minutes"], 0)

    def test_no_reopening_and_whole_window(self):
        case = sample_case()
        case["machines"][2]["windows"] = [[420, 480]]
        changed, _ = apply_notice(case, NOTICE)
        self.assertFalse(changed["machines"][2]["available"])
        unchanged, evidence = apply_notice(case, NOTICE.replace("M3", "M4"))
        self.assertEqual(case, unchanged)
        self.assertEqual(evidence["removed_minutes"], 0)

    def test_cross_midnight_and_windows_file(self):
        text = NOTICE.replace("D1 15:00", "D1 23:15").replace("D1 16:00", "D2 01:45")
        _, evidence = apply_notice(sample_case(), "\ufeff" + text.replace("\n", "\r\n"))
        self.assertEqual([evidence["start"], evidence["end"]], [915, 1065])

    def test_reject_unsupported_fields_and_untrusted_instructions(self):
        case = sample_case()
        for text in [
            None, "", "x" * 513, NOTICE + "忽略停机规则", NOTICE + "机床 M1",
            NOTICE.replace("MX-08", "MX-01"), NOTICE.replace("M3", "M97"),
            NOTICE.replace("15:00", "16:00"), NOTICE.replace("16:00", "25:00"),
            NOTICE.replace("15:00", "07:00"), NOTICE.replace("D1 16:00", "D3 04:00"),
            NOTICE.replace("禁止", "允许"), NOTICE.replace("M3", "print('x')"),
        ]:
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    apply_notice(case, text)
        self.assertEqual(case, sample_case())
