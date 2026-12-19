"""Deterministic workshop inputs, real scheduling and independent validation."""
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from experiments import workshop as ws
from validation import validate


class WorkshopTests(unittest.TestCase):
    def test_predeclared_inputs_cover_both_scales_and_all_resource_types(self):
        self.assertEqual(ws.SEEDS, tuple(range(202600, 202610)))
        self.assertEqual(ws.SIZES, ((12, 30), (20, 100)))
        for machines, orders in ws.SIZES:
            seen = set()
            for seed in ws.SEEDS:
                with self.subTest(machines=machines, seed=seed):
                    case = ws.make_case(machines, orders, seed)
                    self.assertEqual(case, ws.make_case(machines, orders, seed))
                    info = ws._input_summary(case)
                    seen.add(info["case_sha256"])
                    self.assertEqual(case["horizon"], 7 * 24 * 60)
                    self.assertEqual(len(case["machines"]), machines)
                    self.assertEqual(info["active_machines"], machines - 1)
                    self.assertEqual(info["available_minutes"], (machines - 1) * (7 * 960 - 120))
                    self.assertEqual(len(case["orders"]), orders)
                    self.assertTrue(0 < info["waiting_for_stock"] < orders)
                    self.assertEqual(case["event"]["at"], 1560)
                    self.assertIn(info["urgent_release"] - 1560, (30, 60, 90))
                    self.assertEqual(info["urgent_due"], 2040)
                    self.assertEqual(len(case["inventory"]), orders + 1)
                    self.assertLess(len({row["material_id"] for row in case["inventory"]}), orders)
                    self.assertEqual(len(case["tooling"]), info["original_operations"] + 2)
                    self.assertLess(len({row["fixture_id"] for row in case["tooling"]}), orders)
                    for order in case["orders"] + [case["event"]["order"]]:
                        self.assertTrue(2 <= len(order["operations"]) <= 6)
                        self.assertTrue(all(op["duration"] > 0 for op in order["operations"]))
            self.assertEqual(len(seen), len(ws.SEEDS))

    def test_real_local_search_reports_each_policy_and_does_not_mutate_its_input(self):
        case = ws.make_case(12, 30, ws.SEEDS[0])
        before = deepcopy(case)
        with patch.object(ws, "replan", wraps=ws.replan) as searches:
            result = ws.benchmark(case, limit=12)
        self.assertEqual(case, before)
        self.assertEqual([call.args[3] for call in searches.call_args_list], list(ws.POLICIES))
        self.assertTrue(all(call.kwargs == {"limit": 12} for call in searches.call_args_list))
        self.assertTrue(result["full"]["valid"])
        for name in ws.POLICIES:
            candidate = result[name]
            self.assertTrue(candidate["truncated"])
            self.assertEqual(candidate["examined"], 12)
            self.assertTrue(candidate["valid"])
            self.assertEqual(candidate["order_count"], 31)
            self.assertGreater(candidate["frozen"], 0)
            self.assertLessEqual(candidate["change_count"], candidate["scope"])
            self.assertEqual(candidate["machine_changes"], 0)
            self.assertAlmostEqual(candidate["change_rate"],
                                   candidate["change_count"] / result["original_operations"])
            self.assertEqual(candidate["urgent_delay"], max(0, candidate["urgent_end"] - result["urgent_due"]))
            self.assertEqual(candidate["makespan_delta"], candidate["makespan"] - result["full"]["makespan"])
            self.assertEqual(candidate["errors"], {})

    def test_independent_checker_detects_missing_stock_capacity_program_and_equipment(self):
        case = ws.make_case(12, 30, ws.SEEDS[0])
        plan = ws.solve_full(case)
        self.assertTrue(validate(case, plan)["valid"])
        for issue in ("STOCK_SHORT", "TOOL_CAPACITY", "PROGRAM", "UNAVAILABLE"):
            with self.subTest(issue=issue):
                altered = deepcopy(case)
                if issue == "STOCK_SHORT":
                    for row in altered["inventory"]:
                        row["arrivals"] = []
                elif issue == "TOOL_CAPACITY":
                    for row in altered["tooling"]:
                        row["fixture_qty"] = 0
                elif issue == "PROGRAM":
                    altered["tooling"][0]["approved_version"] = "withdrawn"
                else:
                    for machine in altered["machines"]:
                        machine["available"] = False
                report = validate(altered, plan)
                self.assertFalse(report["valid"])
                self.assertIn(issue, {item["code"] for item in report["errors"]})
                self.assertFalse(report["metrics"])

    def test_failed_search_skipped_runs_and_invalid_plans_do_not_publish_metrics(self):
        case = ws.make_case(12, 30, ws.SEEDS[0])
        case["event"]["order"].update(hard_due=True, due=case["event"]["at"])
        unknown = ws.benchmark(case, limit=1)
        for name in ws.POLICIES:
            self.assertEqual(unknown[name]["status"], "unknown")
            self.assertTrue(unknown[name]["truncated"])
            self.assertFalse(unknown[name]["valid"])
            self.assertNotIn("urgent_delay", unknown[name])

        case["event"]["order"]["operations"][0]["machines"] = []
        exhausted = ws.benchmark(case, limit=1)
        self.assertEqual(exhausted["urgent"]["status"], "infeasible")
        self.assertFalse(exhausted["urgent"]["truncated"])
        self.assertEqual(exhausted["urgent"]["examined"], 0)

        case["tooling"][0]["approved_version"] = "withdrawn"
        rejected = ws.benchmark(case, limit=1)
        self.assertEqual(rejected["full"]["errors"], {"PROGRAM": 1})
        self.assertNotIn("makespan", rejected["full"])
        self.assertEqual(rejected["stable"]["status"], "skipped")
        self.assertIsNone(ws.aggregate([rejected], "stable")["failure_rate"])
        failures = ws.aggregate([unknown, exhausted, rejected], "urgent")
        self.assertEqual(failures["attempted"], 2)
        self.assertEqual(failures["failure_rate"], 1)
        self.assertFalse(failures["mean_valid"])
        self.assertEqual(failures["truncated"], 1)
        full = ws.aggregate([unknown, exhausted, rejected], "full")
        self.assertEqual(full["rejected_plans"], 1)
        self.assertAlmostEqual(full["failure_rate"], 1 / 3, places=6)

    def test_archived_results_cover_all_inputs_and_recompute_their_aggregates(self):
        path = Path(__file__).resolve().parents[1] / "outputs/experiments/workshop.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertIn("本机教学仿真", data["scope"])
        self.assertEqual(data["seeds"], list(ws.SEEDS))
        self.assertEqual(data["limit_per_strategy"], ws.LIMIT)
        self.assertEqual([(g["machines"], g["original_orders"]) for g in data["groups"]], list(ws.SIZES))
        for group in data["groups"]:
            runs = group["runs"]
            self.assertEqual([r["seed"] for r in runs], list(ws.SEEDS))
            for run in runs:
                case = ws.make_case(group["machines"], group["original_orders"], run["seed"])
                info = ws._input_summary(case)
                self.assertEqual(info, {k: run[k] for k in info})
                if group["machines"] == 12 and run["seed"] == ws.SEEDS[0]:
                    # Replay one entire local neighborhood. Wall-clock timings may differ.
                    replay = ws.benchmark(case)
                    for name in ("full", *ws.POLICIES):
                        expected = {k: v for k, v in replay[name].items() if k != "solve_ms"}
                        self.assertEqual(expected, {k: v for k, v in run[name].items() if k != "solve_ms"})
                for name in ws.POLICIES:
                    if run[name]["status"] != "skipped":
                        self.assertLessEqual(run[name]["examined"], ws.LIMIT)
                        if run[name]["truncated"]:
                            self.assertEqual(run[name]["examined"], ws.LIMIT)
            for name in ("full", *ws.POLICIES):
                self.assertEqual(ws.aggregate(runs, name), group["summary"][name])
