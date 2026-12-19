"""附件 3 手填排程与反例。测试输入不依赖排程算法生成。"""

from copy import deepcopy
import json
import unittest

from scheduler.sample import sample_case
from validation import compare, validate


def row(oid, machine, begin, end, setup=0):
    return dict(op_id=oid, order_id=oid.split("-")[0], machine_id=machine,
                start=begin, end=end, setup_start=begin - setup)


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.case = sample_case()
        self.base = {"operations": [
            row("WO101-1", "M1", 0, 240),
            row("WO102-1", "M2", 0, 300),
            row("WO101-2", "M3", 240, 420),
            row("WO102-2", "M3", 450, 570, 30),
            row("WO103-1", "M3", 600, 960, 30),
        ]}
        self.after = {"operations": deepcopy(self.base["operations"][:3]) + [
            row("WO104-1", "M1", 270, 390, 30),
            row("WO104-2", "M3", 450, 510, 30),
            row("WO102-2", "M3", 540, 660, 30),
            row("WO103-1", "M3", 690, 1050, 30),
        ]}

    def assert_error(self, code, inserted=False):
        r = validate(self.case, self.after, self.base) if inserted else validate(self.case, self.base)
        self.assertFalse(r["valid"])
        self.assertIn(code, [e["code"] for e in r["errors"]])
        self.assertEqual(r["metrics"], {})
        self.assertTrue(all(e["message"] for e in r["errors"]))

    def test_handwritten_baseline_and_replan(self):
        r = compare(self.case, self.base, {"急件优先": self.after})
        self.assertEqual(json.loads(json.dumps(r)), r)
        m = r["baseline"]["metrics"]
        self.assertEqual(m["makespan"], 960)
        self.assertEqual(m["on_time_count"], 3)
        self.assertEqual(m["setup_minutes"], 60)
        self.assertIsNone(m["machine_load"]["M4"]["utilization"])
        self.assertAlmostEqual(m["utilization"], 1200 / (self.case["horizon"] * 3))
        plan = r["reports"]["急件优先"]
        self.assertEqual(plan["frozen"], ["WO101-1", "WO102-1"])
        self.assertEqual([c["op_id"] for c in plan["changes"]], ["WO102-2", "WO103-1"])
        m = plan["metrics"]
        self.assertEqual(m["makespan"], 1050)
        self.assertEqual(m["makespan_delta"], 90)
        self.assertEqual(m["moved_minutes"], 180)
        self.assertEqual(m["on_time_count"], 4)
        self.assertEqual(m["change_rate"], 0.4)
        self.assertEqual(m["movable_change_rate"], 2/3)
        self.assertEqual(m["setup_minutes"], 120)
        self.assertEqual(m["order_end"]["WO104"], 510)
        self.assertEqual(m["newly_late"], [])

    def test_invalid_rows(self):
        original = deepcopy(self.base)
        for code, idx, delta in [
            ("UNAVAILABLE", 2, {"machine_id": "M4"}),
            ("CAPABILITY", 0, {"machine_id": "M3"}),
            ("TIME", 1, {"start": 0.2}),
            ("TIME", 1, {"start": False}),
            ("DURATION", 0, {"end": 239}),
            ("ORDER", 0, {"order_id": "WO102"}),
            ("HORIZON", 0, {"start": -10, "setup_start": -10}),
            ("PRECEDENCE", 2, {"start": 239, "end": 419, "setup_start": 239}),
            ("SETUP", 3, {"setup_start": 450}),
            ("OVERLAP", 3, {"setup_start": 419, "start": 449, "end": 569}),
        ]:
            with self.subTest(code=code):
                self.base = deepcopy(original)
                self.base["operations"][idx].update(delta)
                self.assert_error(code)

    def test_missing_extra_duplicate(self):
        self.base["operations"].append(self.base["operations"][0])
        self.assert_error("DUPLICATE")
        self.base["operations"][-1] = deepcopy(self.after["operations"][3])
        self.assert_error("EXTRA")
        self.after["operations"].pop()
        self.base["operations"].pop()
        self.assert_error("MISSING", True)

    def test_grade_window_release(self):
        self.case["machines"][2]["grade"] = 1
        self.assert_error("CAPABILITY")
        self.case["machines"][2]["windows"] = [[0, 421], [450, 1100]]
        self.assert_error("WINDOW")
        self.case["orders"][-1]["release"] = 610
        self.assert_error("MATERIAL")

    def test_frozen_at_boundary_and_scope(self):
        self.after["scope"] = []
        self.assert_error("OUT_OF_SCOPE", True)
        self.after["operations"][1] = row("WO102-1", "M2", 10, 310)
        self.after["frozen"] = []
        self.assert_error("FROZEN", True)
        self.after["operations"][1] = self.base["operations"][1]
        self.case["event"]["at"] = 420  # WO102 钻孔恰好开始换型
        self.assert_error("FROZEN", True)
        self.assert_error("BEFORE_EVENT", True)

    def test_hard_and_soft_deadlines(self):
        self.case = sample_case(conflict=True)
        r = compare(self.case, self.base, {"urgent": self.after})["reports"]["urgent"]
        self.assertTrue(r["valid"])
        self.assertEqual(r["metrics"]["original_delay"], 90)
        self.assertEqual(r["metrics"]["newly_late"], ["WO102"])
        self.assertEqual(r["warnings"][0]["code"], "LATE")
        self.case["orders"][1]["hard_due"] = True
        self.assert_error("HARD_DUE", True)

    def test_inventory_is_recomputed(self):
        self.case["inventory"] = [
            dict(order_id=o["order_id"], material_id="A", on_hand=4, reserved=1,
                 pending_qc=1, required=1, arrivals=[dict(qty=1, eta=600, lot_id="L")])
            for o in self.case["orders"]
        ]
        self.assertTrue(validate(self.case, self.base)["valid"])
        for entry in self.case["inventory"]:
            entry["arrivals"][0]["eta"] = 601
        self.assert_error("STOCK_SHORT")
        self.case["inventory"].pop()
        self.assert_error("NO_STOCK")

    def test_tooling(self):
        specs = self.case["tooling"] = [
            dict(op_id=r["op_id"], tool_id="T", tool_qty=3, fixture_id="F",
                 fixture_qty=3, program="NC", required_version="V1", approved_version="V1")
            for r in self.base["operations"]
        ]
        self.assertTrue(validate(self.case, self.base)["valid"])
        specs[0]["approved_version"] = "V2"
        self.assert_error("PROGRAM")
        for spec in specs:
            spec["fixture_qty"] = 1
        self.assert_error("TOOL_CAPACITY")

    def test_candidates_only_valid_distinct_non_dominated(self):
        stable = {"operations": self.base["operations"] + [
            row("WO104-1", "M1", 270, 390, 30), row("WO104-2", "M3", 990, 1050, 30)
        ]}
        worse = deepcopy(self.after)
        worse["operations"][-1] = row("WO103-1", "M3", 700, 1060, 30)
        duplicate = {"operations": list(reversed(self.after["operations"]))}
        result = compare(self.case, self.base, {"urgent": self.after, "duplicate": duplicate,
                                              "worse": worse, "bad": self.base, "stable": stable})
        self.assertEqual(result["nondominated"], ["urgent", "stable"])
        self.assertEqual(set(result["omitted"]), {"duplicate", "worse", "bad"})
        self.assertIn("urgent", result["omitted"]["worse"])
        self.assertEqual(result["reports"]["stable"]["metrics"]["urgent_delay"], 450)
        self.assertEqual(result["reports"]["stable"]["metrics"]["change_count"], 0)
        self.assertEqual(compare(self.case, self.base, {"x": self.base})["nondominated"], [])


if __name__ == "__main__":
    unittest.main()
