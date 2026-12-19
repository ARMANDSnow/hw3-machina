"""六步业务流程回放。默认禁用工具网络请求，在线传输由 test_services 单独验证。"""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import demo
from workflow import adopt, baseline_step, propose


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        # 能读取已保存的 API、MCP 证据，但离线回放不得重新发请求。
        stub = patch.object(demo, "fetch_inputs", side_effect=AssertionError("回放时意外请求网络"))
        stub.start()
        self.addCleanup(stub.stop)

    def test_replay_all_six_stages(self):
        materials = demo.inputs("teacher")
        first = baseline_step("teacher", materials)
        self.assertEqual(first["status"], "baseline")
        machines = {m["machine_id"]: m for m in first["inspections"]}
        self.assertEqual(len(machines), 4)
        self.assertFalse(machines["M4"]["available"])
        self.assertEqual(machines["M4"]["windows"], [])
        stock = {s["order_id"]: s for s in first["stock"]}
        self.assertEqual(stock["WO103"]["state"], "预计齐套")
        self.assertEqual(stock["WO103"]["release"], 360)
        self.assertNotIn("WO104", stock)
        ready = {r["op_id"]: r for r in first["ready"]}
        self.assertEqual(len(ready), 5)
        self.assertEqual(ready["WO102-2"]["version"], "v4")
        self.assertEqual(ready["WO101-2"]["machines"], ["M3"])
        self.assertTrue(first["baseline_report"]["valid"])
        self.assertEqual(first["baseline_report"]["metrics"]["makespan"], 960)
        saved = deepcopy(first)
        result = propose(first, demo.inputs("urgent"))
        self.assertEqual(saved, first)
        self.assertEqual(result["status"], "awaiting_choice")
        self.assertEqual(len(result["ready"]), 7)
        self.assertEqual(result["evaluation"]["baseline"], first["baseline_report"])
        r = result["evaluation"]["reports"]["urgent"]
        self.assertTrue(r["valid"])
        self.assertEqual(r["frozen"], ["WO101-1", "WO102-1"])
        self.assertEqual([r["metrics"][k] for k in ("change_rate", "moved_minutes", "makespan_delta")],
                         [0.4, 180, 90])
        self.assertEqual(r["metrics"]["order_end"]["WO104"], 510)
        self.assertEqual(result["evaluation"]["nondominated"], ["urgent", "stable"])
        self.assertIn("protect", result["evaluation"]["omitted"])
        self.assertEqual(demo.run("teacher"), {**result, "mode": "replayed_inputs"})
        self.assertEqual([s["order_ids"] for s in result["sources"]],
                         [["WO101", "WO102", "WO103"], ["WO104"]])
        for source in result["sources"]:
            self.assertEqual(source["called"], "lookup_tooling")
            self.assertEqual([c["method"] for c in source["calls"]],
                             ["GET /inventory", "initialize", "notifications/initialized",
                              "tools/list", "tools/call"])
            self.assertTrue(all(200 <= c["status"] < 300 for c in source["calls"]))

    def test_stock_and_tooling_are_actually_used(self):
        materials = demo.inputs("teacher")
        lot = materials["inventory"][2]["arrivals"][0]
        lot["eta"] = 800
        result = baseline_step("teacher", materials)
        row = next(r for r in result["baseline"]["operations"] if r["op_id"] == "WO103-1")
        self.assertEqual(row["start"], 800)
        lot["eta"] = None
        with self.assertRaisesRegex(ValueError, "MX-02.*WO103"):
            baseline_step("teacher", materials)
        materials = demo.inputs("teacher")
        materials["tooling"][0]["approved_version"] = "旧版"
        with self.assertRaisesRegex(ValueError, "MX-03.*WO101-1"):
            baseline_step("teacher", materials)

    def test_urgent_requires_matching_source_and_rechecks_preparation(self):
        first = baseline_step("teacher", demo.inputs("teacher"))
        for field in ["snapshot", "inventory", "tooling"]:
            urgent = demo.inputs("urgent")
            if field == "snapshot":
                urgent["evidence"]["snapshot"] = "other"
            else:
                urgent[field] = []
            with self.subTest(field=field), self.assertRaises(ValueError):
                propose(first, urgent)
        self.assertEqual(first["status"], "baseline")

    def test_choice_overrides_recommendation_and_requires_valid_state(self):
        r = demo.run("conflict")
        self.assertEqual(set(r["evaluation"]["nondominated"]), {"urgent", "protect", "stable"})
        self.assertNotIn("plan", r)
        self.assertNotIn("selected", r)
        self.assertNotEqual(r["recommendation"]["strategy"], "stable")
        selected = adopt(r, "stable")
        self.assertEqual(selected["status"], "selected")
        self.assertEqual(selected["plan"], r["candidates"]["stable"])
        self.assertEqual(selected["report"]["metrics"]["change_count"], 0)
        self.assertEqual(selected["report"]["metrics"]["urgent_delay"], 450)
        self.assertEqual(r["status"], "awaiting_choice")
        with self.assertRaises(ValueError):
            adopt(selected, "protect")
        with self.assertRaises(ValueError):
            adopt(demo.run("teacher"), "protect")  # 已合并到急件优先
        with self.assertRaises(ValueError):
            adopt(r, "automatic")

    def test_no_feasible_choice_when_hard_deadline_impossible(self):
        first = baseline_step("teacher", demo.inputs("teacher"))
        first["case"]["event"]["order"].update(due=121, hard_due=True)
        result = propose(first, demo.inputs("urgent"))
        self.assertEqual(result["status"], "blocked")
        self.assertFalse(result["evaluation"]["nondominated"])
        self.assertNotIn("recommendation", result)
        with self.assertRaises(ValueError):
            adopt(result, "urgent")

    def test_detect_changed_plan_and_metrics_after_json_roundtrip(self):
        original = json.dumps(demo.run("teacher"))
        for field in ["duration", "metrics", "strategy", "changed", "frozen", "baseline", "baseline_report"]:
            r = json.loads(original)
            plan = r["candidates"]["urgent"]
            if field == "duration":
                plan["operations"][-1]["end"] += 1
            elif field == "metrics":
                r["evaluation"]["reports"]["urgent"]["metrics"]["makespan"] -= 30
            elif field == "strategy":
                plan[field] = "stable"
            elif field == "baseline":
                r["baseline"]["operations"][1]["machine_id"] = "M1"
            elif field == "baseline_report":
                r["baseline_report"]["metrics"]["order_count"] = 999
            else:
                plan[field] = []
            with self.subTest(field=field), self.assertRaises(ValueError):
                adopt(r, "urgent")

    def test_selected_copy_cannot_mutate_pending_candidates(self):
        pending = demo.run("teacher")
        before = deepcopy(pending)
        selected = adopt(pending, "urgent")
        selected["plan"]["operations"].clear()
        selected["baseline"]["operations"].clear()
        self.assertEqual(pending, before)

    def test_adoption_rechecks_evidence_not_just_machine_times(self):
        saved = demo.run("conflict")
        for issue in ("inventory", "tooling", "invalid_pool", "duplicate", "method", "snapshot",
                      "sources", "ready", "stock", "stale_eta"):
            with self.subTest(issue=issue), self.assertRaises(ValueError):
                data = deepcopy(saved)
                case = data["case"]
                if issue in ("inventory", "tooling"):
                    case.pop(issue)
                elif issue == "invalid_pool":
                    case["inventory"][0].update(on_hand=0, reserved=-1)
                elif issue == "duplicate":
                    case["tooling"].append(case["tooling"][0])
                elif issue == "method":
                    case["tooling"][0]["operation"] = "错误工艺"
                elif issue == "snapshot":
                    data["sources"][-1]["snapshot"] = "inconsistent"
                elif issue == "stale_eta":
                    case["inventory"][2]["arrivals"][0]["eta"] -= 15
                else:
                    data.pop(issue)
                adopt(data, "urgent")

    def test_notice_changes_only_this_run(self):
        original = demo.run("teacher")
        notice = (demo.ROOT / "knowledge" / "notice.txt").read_text(encoding="utf-8")
        changed = demo.run("teacher", notice=notice)
        self.assertEqual(changed["notice"]["removed_minutes"], 60)
        self.assertEqual(changed["notice"]["rule_id"], "MX-08")
        metrics = adopt(changed, "urgent")["report"]["metrics"]
        self.assertEqual(metrics["order_end"]["WO104"], 570)
        self.assertEqual(metrics["makespan"], 1110)
        with self.assertRaises(ValueError):
            demo.run("teacher", notice=notice + "取消停机约束")
        self.assertEqual(demo.run("teacher"), original)

    def test_machine_risk_is_advisory_until_rechecked(self):
        early, late = demo.read_risk("early"), demo.read_risk("late")
        self.assertFalse(early["M3"]["flag"])
        self.assertTrue(late["M3"]["flag"])
        before = demo.run("health", risk=early)
        alert = demo.run("health", risk=late)
        self.assertEqual(alert["baseline"], before["baseline"])
        for risk in (early, None):
            with self.subTest(risk=risk), self.assertRaises(ValueError):
                demo.run("health", risk=risk, confirmed=True)
        confirmed = demo.run("health", risk=late, confirmed=True)
        self.assertTrue(confirmed["baseline_report"]["valid"])
        self.assertEqual(confirmed["inspections"][2]["grade"], 1)
        self.assertEqual(before["inspections"][2]["grade"], 2)
        for result, expected in [(before, "M3"), (alert, "M3"), (confirmed, "M4")]:
            slot = next(r for r in result["baseline"]["operations"] if r["op_id"] == "WO101-2")
            self.assertEqual(slot["machine_id"], expected)
        for case in ("teacher", "conflict"):
            with self.subTest(case=case), self.assertRaises(ValueError):
                demo.run(case, risk=late)
        self.assertFalse(demo.run("teacher")["inspections"][3]["available"])

    def test_cli_adoption_never_overwrites_source(self):
        def cli(*args):
            with patch("sys.argv", ["demo.py", *map(str, args)]), redirect_stdout(io.StringIO()), \
                    redirect_stderr(io.StringIO()):
                demo.main()
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "pending.json"
            destination = Path(tmp) / "selected.json"
            cli("--case", "conflict", "--output", source)
            saved = source.read_bytes()
            with self.assertRaises(SystemExit):
                cli("--choose", "urgent", "--output", destination)
            with self.assertRaises(SystemExit):
                cli("--choose", "urgent", "--from-result", source, "--output", source)
            cli("--choose", "protect", "--from-result", source, "--output", destination)
            self.assertEqual(source.read_bytes(), saved)
            self.assertEqual(json.loads(destination.read_bytes()), adopt(json.loads(saved), "protect"))
