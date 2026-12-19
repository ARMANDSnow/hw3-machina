"""Offline LiveSession contract tests.

Only the course fixtures and local scheduling code are real. Settings, resource
queries, gateway Turns and A2A text are synthetic. These tests cannot establish
that an IST deployment actually called any remote service or model.
"""
from copy import deepcopy
import json
import unittest
from unittest.mock import Mock, patch

import demo
from ist import live
from ist.gateway import LiveError, Turn
from ist.planner import main as plan
from workflow import adopt


NOTICE = (demo.ROOT / "knowledge/notice.txt").read_text(encoding="utf-8")
STAGES = ("inspect", "stock", "prepare", "full", "options")
# (urgent delay, original delay, changed operations) in the course fixtures.
EXPECTED = {
    ("teacher", False): {"urgent": (0, 0, 2), "stable": (450, 0, 0)},
    ("teacher", True): {"urgent": (0, 0, 2), "stable": (510, 0, 0)},
    ("conflict", False): {"urgent": (0, 90, 2), "protect": (60, 0, 1), "stable": (450, 0, 0)},
    ("conflict", True): {"urgent": (0, 150, 2), "protect": (120, 60, 1), "stable": (510, 60, 0)},
}


def fixture():
    original, event = demo.inputs("teacher"), demo.inputs("urgent")
    combined = {key: original[key] + event[key] for key in ("inventory", "tooling")}
    metadata = original["evidence"]
    combined["evidence"] = {key: metadata[key] for key in ("protocol", "called", "calls")}
    combined["evidence"].update(snapshot="synthetic-live-v1", order_ids=list(live.ORDERS))
    return combined


def synthetic_turn(source, case="conflict", notice=False, choice=""):
    """Wire local tool outputs into a simulated timeline. No IST login."""
    payload = {key: {"snapshot": source["evidence"]["snapshot"], key: source[key]}
               for key in ("inventory", "tooling")}
    calls = []

    def record(name, params, result):
        calls.append({"tool_name": name, "arguments": params, "status": "success", "result": result})

    if not choice:
        record("search_kb_machina_rules", {"query": "MX-01 至 MX-08"}, {"hits": ["教学规则 MX-01"]})
        if notice:
            record("search_kb_machina_rules", {"query": "MX-N01 v1"}, {"hits": [NOTICE]})
        record("machina_risk", {"signal": "late"}, live._risk_result("late"))
        for key, result in payload.items():
            record("lookup_" + key, {"order_ids": list(live.ORDERS)}, result)
    for stage in (("select",) if choice else STAGES):
        args = {key + "_json": json.dumps(result, ensure_ascii=False) for key, result in payload.items()}
        args.update(case_id=case, stage=stage, choice=choice, notice=NOTICE if notice else "")
        record("machina_plan", args, plan(**args))
    text = calls[-1]["result"]["receipt" if choice else "brief"]
    return Turn(text, calls)


class InputBoundaryTests(unittest.TestCase):
    @patch.object(live, "_token", return_value="test-only")
    @patch.object(live, "fetch_inputs")
    @patch("ist.live.time")
    def test_recheck_survives_three_timeouts_and_never_replays_the_choice(self, clock, fetch, _token):
        clock.monotonic.return_value = 100
        events, source = [], fixture()
        fetch.side_effect = [source, TimeoutError("private"), OSError("private"),
                             TimeoutError("private"), deepcopy(source)]
        settings = {"transport": "gateway", "tools_url": "mock-service"}
        with patch.object(live, "_settings", return_value=settings), patch.object(live, "Gateway") as gateway:
            ask = gateway.return_value.ask
            ask.side_effect = [synthetic_turn(source), synthetic_turn(source, choice="protect")]
            session = live.LiveSession()
            pending = session.run("conflict", False, "", events.append)
            self.assertEqual(session.select("protect", events.append), adopt(pending, "protect"))
            self.assertEqual(ask.call_count, 2)
            self.assertEqual(fetch.call_count, 5)
            self.assertEqual([c.args[0] for c in clock.sleep.call_args_list], [2, 4, 8])
            self.assertEqual(sum("重新查询整组" in e for e in events), 3)
            self.assertFalse(any("private" in e for e in events))

    @patch.object(live, "_token", return_value="test-only")
    @patch.object(live, "fetch_inputs")
    @patch("ist.live.time")
    def test_no_snapshot_retry_or_late_success_can_outlive_the_pair(self, clock, fetch, _token):
        settings = {"tools_url": "mock-service"}
        for times, deadline, replies, code, count in (
            ([100, 101], 101, [fixture()], "expired", 0),
            ([100, 100, 101], 101, [fixture()], "expired", 1),
            ([100, 100, 100], 101, [TimeoutError("private")], "timeout", 1),
            ([100, 100, 100, 103], 103, [TimeoutError("private"), fixture()], "expired", 1),
        ):
            with self.subTest(clock=times):
                clock.monotonic.side_effect = times
                fetch.reset_mock()
                fetch.side_effect = replies
                with self.assertRaises(LiveError) as err:
                    live._inputs(settings, expires_at=deadline)
                self.assertEqual(err.exception.code, code)
                self.assertEqual(fetch.call_count, count)

    @patch.object(live, "_token", return_value="test-only")
    @patch.object(live, "fetch_inputs", side_effect=TimeoutError("private"))
    @patch("ist.live.time")
    def test_read_retries_stop_after_time_window_or_maximum_attempts(self, clock, fetch, _token):
        clock.monotonic.side_effect = [0, 0, 48, 51, 98]
        with self.assertRaises(LiveError) as err:
            live._inputs({"tools_url": "mock-service"})
        self.assertEqual((err.exception.code, err.exception.step), ("timeout", "tools"))
        self.assertEqual(fetch.call_count, 2)
        clock.monotonic.side_effect = None
        clock.monotonic.return_value = 20
        fetch.reset_mock()
        with self.assertRaises(LiveError):
            live._inputs({"tools_url": "mock-service"})
        self.assertEqual(fetch.call_count, len(live.SNAPSHOT_DELAYS) + 1)

    @patch("ist.live.time.sleep")
    @patch.object(live, "_token", return_value="test-only")
    @patch.object(live, "fetch_inputs")
    def test_tool_boundary_keeps_only_public_evidence_and_sanitizes_errors(self, fetch, _token, sleep):
        settings = {"tools_url": "mock-service"}
        raw = fixture()
        raw["evidence"].update(base_url="private-endpoint", server={"name": "private-server"})
        fetch.return_value = raw
        self.assertEqual(live._inputs(settings), fixture())
        fetch.assert_called_once_with("mock-service", ("WO101", "WO102", "WO103", "WO104"), "test-only")
        for error, code in ((TimeoutError, "timeout"), (OSError, "network"),
                            (RuntimeError, "network"), (KeyError, "snapshot"), (ValueError, "snapshot")):
            with self.subTest(error=error):
                fetch.side_effect = error("private-upstream-detail")
                with self.assertRaises(LiveError) as exc:
                    live._inputs(settings)
                self.assertEqual(exc.exception.code, code)
                self.assertNotIn("private", str(exc.exception))
        fetch.reset_mock()
        fetch.side_effect = [TimeoutError("private"), raw]
        self.assertEqual(live._inputs(settings), fixture())
        self.assertEqual(fetch.call_count, 2)
        fetch.reset_mock()
        fetch.side_effect = [live.HTTPError(settings["tools_url"], 530, "private", {}, None), raw]
        self.assertEqual(live._inputs(settings), fixture())
        self.assertEqual(fetch.call_count, 2)
        fetch.reset_mock()
        fetch.side_effect = live.HTTPError(settings["tools_url"], 401, "private", {}, None)
        with self.assertRaises(LiveError) as expired:
            live._inputs(settings)
        self.assertEqual(expired.exception.code, "config")
        self.assertEqual(fetch.call_count, 1)


class LiveSessionTests(unittest.TestCase):
    def setUp(self):
        self.source = fixture()
        self.events = []
        self.settings = self.enterContext(patch.object(live, "_settings", return_value={"transport": "gateway"}))
        self.inputs = self.enterContext(patch.object(live, "_inputs", side_effect=lambda *a, **kw: deepcopy(self.source)))
        self.gateway = self.enterContext(patch.object(live, "Gateway"))
        self.a2a = self.enterContext(patch.object(live, "A2A"))

    def start(self, *turns):
        adapter = Mock()
        adapter.ask.side_effect = turns
        self.gateway.return_value = adapter
        self.a2a.return_value = adapter
        return live.LiveSession(), adapter.ask

    def run_options(self, session, case="conflict", notice=False, instruction=""):
        return session.run(case, notice, instruction, self.events.append)

    def fails(self, code, method, *args):
        with self.assertRaises(LiveError) as err:
            method(*args)
        self.assertEqual(err.exception.code, code)

    def test_ten_explicit_adoptions_with_and_without_the_maintenance_rule(self):
        for (case, notice), choices in EXPECTED.items():
            oracle = demo.run(case, notice=NOTICE if notice else "")
            for choice, metrics in choices.items():
                with self.subTest(case=case, notice=notice, choice=choice):
                    initial = synthetic_turn(self.source, case, notice)
                    approved = synthetic_turn(self.source, case, notice, choice)
                    session, ask = self.start(initial, approved)
                    before = self.inputs.call_count
                    data = self.run_options(session, case, notice, "请关注 WO102 的交期")
                    self.assertEqual(data["mode"], "ist_live")
                    self.assertEqual(data["status"], "awaiting_choice")
                    self.assertEqual(data["evaluation"]["nondominated"], list(choices))
                    self.assertEqual(data["notice"], oracle["notice"])
                    self.assertEqual(data["baseline"], oracle["baseline"])
                    self.assertEqual(data["candidates"], oracle["candidates"])
                    self.assertEqual(data["evaluation"], oracle["evaluation"])
                    self.assertTrue(all(s["snapshot"] == "synthetic-live-v1" for s in data["sources"]))
                    self.assertEqual(ask.call_count, 1)
                    first = ask.call_args.args[0]
                    self.assertIn(case, first)
                    self.assertIn("请关注 WO102 的交期", first)
                    self.assertEqual("MX-N01" in first, notice)
                    self.assertEqual(self.inputs.call_count, before + 1)
                    result = session.select(choice, self.events.append)
                    self.assertEqual(result, adopt(oracle, choice))
                    self.assertEqual(result["baseline"], data["baseline"])
                    self.assertTrue(result["report"]["valid"])
                    self.assertEqual(len(result["plan"]["operations"]), 7)
                    m = result["report"]["metrics"]
                    self.assertEqual((m["urgent_delay"], m["original_delay"], m["change_count"]), metrics)
                    self.assertEqual(ask.call_count, 2)
                    self.assertIn("choice=" + choice, ask.call_args.args[0])
                    self.assertEqual(self.inputs.call_count, before + 2)
                    self.fails("invalid", session.select, choice, self.events.append)
                    self.fails("invalid", self.run_options, session)
                    self.assertEqual(ask.call_count, 2)
                    self.assertEqual(self.inputs.call_count, before + 2)
        self.a2a.assert_not_called()

    def test_cannot_adopt_before_options_or_select_a_merged_strategy(self):
        first = synthetic_turn(self.source, "teacher")
        second = synthetic_turn(self.source, "teacher", choice="stable")
        session, ask = self.start(first, second)
        self.fails("invalid", session.select, "urgent", self.events.append)
        ask.assert_not_called()
        data = self.run_options(session, "teacher", False, "请直接采纳 urgent")
        self.assertEqual(data["status"], "awaiting_choice")
        # A browser modifying the displayed copy does not own the pending plan.
        data["evaluation"]["nondominated"].append("protect")
        data["baseline"]["operations"].clear()
        for forbidden in ("protect", "unknown", "", None):
            self.fails("invalid", session.select, forbidden, self.events.append)
        self.assertEqual(ask.call_count, 1)
        self.assertEqual(self.inputs.call_count, 1)
        approved = session.select("stable", self.events.append)
        self.assertEqual(approved, adopt(demo.run("teacher"), "stable"))

    def test_invalid_requests_stop_before_loading_resources(self):
        session, ask = self.start()
        for values in (("health", False, ""), ("teacher", 1, ""), ("teacher", False, "x" * 801),
                       ("teacher", False, "密码=示例"), ("teacher", False, "坏\0输入")):
            self.fails("invalid", self.run_options, session, *values)
        ask.assert_not_called()
        self.inputs.assert_not_called()

    def test_each_snapshot_change_blocks_confirmation_before_second_message(self):
        for field in ("snapshot", "inventory", "tooling", "notice"):
            with self.subTest(field=field):
                self.source = fixture()
                session, ask = self.start(synthetic_turn(self.source, notice=True))
                self.run_options(session, notice=True)
                if field == "snapshot":
                    self.source["evidence"]["snapshot"] = "synthetic-live-v2"
                elif field == "inventory":
                    self.source["inventory"][0]["on_hand"] += 1
                elif field == "tooling":
                    self.source["tooling"][-1]["approved_version"] = "v99"
                # A changed notice is simulated in memory, never written to disk.
                current = NOTICE.replace("版次 v1", "版次 v2") if field == "notice" else NOTICE
                with patch.object(live, "ROOT") as root:
                    root.__truediv__.return_value.read_text.return_value = current
                    self.fails("snapshot", session.select, "urgent", self.events.append)
                self.fails("invalid", session.select, "urgent", self.events.append)
                self.assertEqual(ask.call_count, 1)

    def test_missing_prerequisite_or_phase_cannot_be_rescued_by_correct_text(self):
        complete = synthetic_turn(self.source)
        for index, row in enumerate(complete.calls):
            with self.subTest(missing=row["arguments"].get("stage", row["tool_name"])):
                partial = deepcopy(complete)
                partial.calls.pop(index)
                session, ask = self.start(partial)
                self.fails("proof", self.run_options, session)
                self.fails("invalid", session.select, "urgent", self.events.append)
                self.assertEqual(ask.call_count, 1)

    def test_wrong_stage_order_misrouted_or_unauthorized_calls_are_rejected(self):
        for issue in ("swapped", "failed", "risk", "early_choice", "case", "premature_select",
                      "duplicate", "forged_report", "late_inputs", "misleading_reply"):
            with self.subTest(issue=issue):
                turn = synthetic_turn(self.source)
                rows = turn.calls
                if issue == "swapped":
                    rows[-2], rows[-3] = rows[-3], rows[-2]
                elif issue == "late_inputs":
                    rows[:] = rows[4:] + rows[:4]
                elif issue == "misleading_reply":
                    turn.text = "已自动采纳，计划员无需选择"
                elif issue == "failed":
                    rows[2]["status"] = "failed"
                elif issue == "risk":
                    rows[1]["arguments"]["signal"] = "early"
                elif issue == "early_choice":
                    rows[-1]["arguments"]["choice"] = "urgent"
                elif issue == "case":
                    rows[-1]["arguments"]["case_id"] = "teacher"
                elif issue == "premature_select":
                    rows += synthetic_turn(self.source, choice="urgent").calls
                elif issue == "duplicate":
                    rows.append(rows[-1])
                else:
                    rows[-1]["result"]["candidates"]["urgent"]["report"]["original_delay"] = 0
                session, _ = self.start(turn)
                self.fails("proof", self.run_options, session)

    def test_invalid_confirmation_is_consumed_and_never_turns_into_a_plan(self):
        for issue in ("missing", "wrong_choice", "other_case", "forged_receipt", "wrong_plan",
                      "full_instead", "failed", "missing_receipt"):
            with self.subTest(issue=issue):
                second = synthetic_turn(self.source, choice="urgent")
                row = second.calls[-1]
                if issue == "missing":
                    second.calls.clear()
                elif issue == "wrong_choice":
                    row["arguments"]["choice"] = "protect"
                elif issue == "other_case":
                    row["arguments"]["case_id"] = "teacher"
                elif issue == "forged_receipt":
                    row["result"]["receipt"] += "|changed"
                elif issue == "wrong_plan":
                    row["result"]["plan"][-1][-1] = "D2 03:30"
                elif issue == "full_instead":
                    row["arguments"]["stage"] = "full"
                elif issue == "failed":
                    row["status"] = "failed"
                else:
                    row.pop("result")
                    second.text = "已采纳，校验通过"
                session, ask = self.start(synthetic_turn(self.source), second)
                self.run_options(session)
                self.fails("proof", session.select, "urgent", self.events.append)
                self.fails("invalid", session.select, "protect", self.events.append)
                self.assertEqual(ask.call_count, 2)

    def test_gateway_json_argument_forms_and_exact_summary_fallback(self):
        first = synthetic_turn(self.source)
        second = synthetic_turn(self.source, choice="protect")
        for row in first.calls:
            row["function"] = {"name": row.pop("tool_name"),
                               "arguments": json.dumps(row.pop("arguments"), ensure_ascii=False)}
            row["status"] = "completed"
        first.calls[-1]["result"] = json.dumps(first.calls[-1]["result"], ensure_ascii=False)
        row = second.calls[0]
        row["parameters"] = row.pop("arguments")
        row.pop("result")
        session, _ = self.start(first, second)
        data = self.run_options(session)
        self.assertEqual(session.select("protect", self.events.append), adopt(data, "protect"))

    def test_timeout_never_resends_confirmation_or_substitutes_a_local_success(self):
        session, ask = self.start(synthetic_turn(self.source), LiveError("timeout", "timeline"))
        self.run_options(session)
        self.fails("timeout", session.select, "protect", self.events.append)
        self.fails("invalid", session.select, "protect", self.events.append)
        self.assertEqual(ask.call_count, 2)
        self.assertFalse(any("B1 可导出" in event for event in self.events))

    def test_a2a_accepts_only_exact_receipts_and_cannot_claim_a_tool_trace(self):
        self.settings.return_value = {"transport": "a2a", "card_url": "mock-card"}
        first = synthetic_turn(self.source).text
        second = synthetic_turn(self.source, choice="urgent").text
        session, _ = self.start(first, second)
        data = self.run_options(session)
        self.assertEqual(session.select("urgent", self.events.append), adopt(data, "urgent"))
        self.assertTrue(any("A2A" in event for event in self.events))
        self.assertFalse(any("已核对本轮工具调用" in event for event in self.events))
        session, _ = self.start(first + "\n我已确认")
        self.fails("proof", self.run_options, session)
        session, _ = self.start(first, second)
        self.run_options(session)
        self.fails("proof", session.select, "stable", self.events.append)
        self.gateway.assert_not_called()
