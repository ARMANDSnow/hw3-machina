"""附件算例、插单边界与分级优化对照。"""

import unittest
from copy import deepcopy
from importlib.util import find_spec

from scheduler.cp import solve_cp
from scheduler.engine import replan, solve_full
from scheduler.sample import sample_case


def indexed(plan):
    return {row["op_id"]: row for row in plan["operations"]}


def timetable(plan):
    return {k: (r["machine_id"], r["setup_start"], r["start"], r["end"])
            for k, r in indexed(plan).items()}


class TestDispatch(unittest.TestCase):
    def test_teacher_full_and_local(self):
        case = sample_case()
        baseline = solve_full(case)
        expected = {
            "WO101-1": ("M1", 0, 0, 240), "WO102-1": ("M2", 0, 0, 300),
            "WO101-2": ("M3", 240, 240, 420), "WO102-2": ("M3", 420, 450, 570),
            "WO103-1": ("M3", 570, 600, 960),
        }
        self.assertEqual(timetable(baseline), expected)
        saved = deepcopy(baseline)
        result = replan(case, baseline, case["event"], "urgent")
        self.assertEqual(result["frozen"], ["WO101-1", "WO102-1"])
        self.assertEqual(result["changed"], ["WO102-2", "WO103-1"])
        self.assertEqual(result["scope"], ["WO102-2", "WO103-1"])
        self.assertEqual(timetable(result), {
            **expected, "WO104-1": ("M1", 240, 270, 390), "WO104-2": ("M3", 420, 450, 510),
            "WO102-2": ("M3", 510, 540, 660), "WO103-1": ("M3", 660, 690, 1050),
        })
        self.assertEqual(baseline, saved)
        self.assertEqual(case, sample_case())

    def test_conflict(self):
        case = sample_case(True)
        base = solve_full(case)
        for strategy, finish, flange, n in [
            ("urgent", 510, 660, 2), ("protect", 660, 570, 1), ("stable", 1050, 570, 0)
        ]:
            with self.subTest(strategy=strategy):
                plan = replan(case, base, case["event"], strategy)
                self.assertEqual(indexed(plan)["WO104-2"]["end"], finish)
                self.assertEqual(indexed(plan)["WO102-2"]["end"], flange)
                self.assertEqual(len(plan["changed"]), n)

    def test_freeze_includes_setup_boundary(self):
        case = sample_case()
        base = solve_full(case)
        event = dict(case["event"], at=420)
        plan = replan(case, base, event, "urgent")
        self.assertIn("WO102-2", plan["frozen"])
        self.assertEqual(indexed(base)["WO102-2"], indexed(plan)["WO102-2"])
        self.assertGreaterEqual(indexed(plan)["WO104-1"]["setup_start"], 420)

    def test_hard_due_and_search_limit(self):
        case = sample_case(True)
        case["orders"][1]["hard_due"] = True
        event = case["event"]
        event["order"]["hard_due"] = True
        base = solve_full(case)
        self.assertEqual(replan(case, base, event, "urgent")["status"], "infeasible")
        limited = replan(case, base, event, "urgent", limit=1)
        self.assertEqual(limited["status"], "unknown")
        self.assertTrue(limited["truncated"])
        case["orders"][1]["hard_due"] = False
        self.assertEqual(replan(case, base, event, "stable")["status"], "feasible")

    def test_greedy_deadline_miss_is_not_an_infeasibility_proof(self):
        case = sample_case(True)
        case["orders"][2].update(hard_due=True, due=900)
        # 贪心先钻 WO102，导致 WO103 第 960 分钟完工。优先加工 WO103 可在 810 完工。
        failed = solve_full(case)
        self.assertEqual(failed["status"], "unknown")
        self.assertFalse(failed["operations"])
        self.assertIn("硬交期", failed["reason"])
        case["orders"][2]["due"] = 719  # 第 360 分钟到料，加工至少 360 分钟。
        self.assertEqual(solve_full(case)["status"], "infeasible")

    def test_greedy_machine_dead_end_has_an_alternative(self):
        case = sample_case()
        case["horizon"] = 300
        case["orders"] = case["orders"][:2]
        for order in case["orders"]:
            order["operations"] = order["operations"][:1]
        case["orders"][1]["operations"][0]["machines"] = ["M1"]
        # WO101 同时可用 M1/M2，但贪心先选 M1 会挤掉 WO102。
        self.assertEqual(solve_full(case)["status"], "unknown")
        case["orders"][0]["operations"][0]["machines"] = ["M2"]
        self.assertEqual(solve_full(case)["status"], "feasible")

    def test_feasible_truncation_and_exact_limit(self):
        case = sample_case()
        base = solve_full(case)
        small = replan(case, base, case["event"], "urgent", limit=1)
        self.assertEqual(small["status"], "feasible")
        self.assertTrue(small["truncated"])
        complete = replan(case, base, case["event"], "urgent")
        exact = replan(case, base, case["event"], "urgent", limit=complete["examined"])
        self.assertFalse(exact["truncated"])
        self.assertEqual(exact, complete)

    def test_windows_include_setup_and_grade(self):
        case = sample_case()
        case["machines"][2]["windows"] = [[0, 440], [460, 2160]]
        plan = solve_full(case)
        self.assertEqual(indexed(plan)["WO102-2"]["setup_start"], 460)
        self.assertEqual(indexed(plan)["WO102-2"]["start"], 490)
        case["machines"][2]["grade"] = 1
        self.assertEqual(solve_full(case)["status"], "infeasible")
        case["machines"][3].update(available=True, grade=2, windows=[[0, 2160]])
        self.assertEqual(indexed(solve_full(case))["WO102-2"]["machine_id"], "M4")

    def test_reentrant_machine_no_setup_on_same_order(self):
        case = sample_case()
        case["orders"] = case["orders"][:1]
        case["orders"][0]["operations"][1]["machines"] = ["M1"]
        plan = solve_full(case)
        self.assertEqual(timetable(plan)["WO101-2"], ("M1", 240, 240, 420))

    def test_independent_branch_cannot_move(self):
        case = sample_case()
        case["machines"].append(dict(case["machines"][0], machine_id="M5"))
        op = dict(case["orders"][2]["operations"][0], op_id="EX-1", machines=["M5"])
        case["orders"].append(dict(order_id="EX", operations=[op], release=250, due=900))
        base = solve_full(case)
        result = replan(case, base, case["event"], "urgent")
        self.assertNotIn("EX-1", result["scope"])
        self.assertEqual(indexed(base)["EX-1"], indexed(result)["EX-1"])

    def test_duplicate_order_and_bad_event_rejected(self):
        case = sample_case()
        base = solve_full(case)
        with self.assertRaises(ValueError):
            replan(case, base, dict(at=90, order=case["orders"][0]), "urgent")
        with self.assertRaises(ValueError):
            replan(case, base, dict(case["event"], at=-1), "urgent")
        with self.assertRaises(ValueError):
            replan(case, base, case["event"], "missing")


@unittest.skipUnless(find_spec("ortools"), "可选 CP-SAT 对照实验需要 OR-Tools")
class TestGlobalOptimization(unittest.TestCase):
    def test_constraint_solver_recovers_a_greedy_deadline_miss(self):
        case = sample_case(True)
        case["orders"][2].update(hard_due=True, due=900)
        plan = solve_cp(case)
        self.assertEqual(plan["status"], "feasible")
        self.assertEqual(indexed(plan)["WO103-1"]["end"], 810)

    def test_global_can_resequence_while_local_cannot(self):
        case = sample_case()
        base = solve_cp(case)
        self.assertTrue(base["optimal"])
        self.assertEqual(timetable(base), timetable(solve_full(case)))
        result = solve_cp(case, base, case["event"])
        self.assertTrue(result["optimal"])
        self.assertEqual(result["changed"], ["WO102-2"])
        self.assertEqual(timetable(result)["WO102-2"], ("M3", 960, 990, 1110))
        self.assertEqual(indexed(result)["WO104-2"]["end"], 510)

    def test_global_conflict(self):
        case = sample_case(True)
        base = solve_full(case)
        for strategy in ("urgent", "protect", "stable"):
            cp = solve_cp(case, base, case["event"], strategy)
            self.assertTrue(cp["optimal"])
            self.assertEqual(timetable(cp), timetable(replan(case, base, case["event"], strategy)))

    def test_impossible_and_insufficient_budget(self):
        case = sample_case()
        self.assertEqual(solve_cp(case, timeout=1e-12)["status"], "unknown")
        case["orders"][0].update(hard_due=True, due=1)
        self.assertEqual(solve_cp(case)["status"], "infeasible")
