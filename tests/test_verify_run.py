"""Synthetic IST export fixtures only. Never open a user profile or a service."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import demo
from ist.live import ORDERS, _risk_result
from ist.planner import main as plan
from ist.verify_run import VerificationError, main, verify, verify_run
from workflow import adopt


RULES = (demo.ROOT / "knowledge/rules.txt").read_text(encoding="utf-8")
NOTICE = (demo.ROOT / "knowledge/notice.txt").read_text(encoding="utf-8")
MARKER = "PRIVATE-TEST-MARKER"
CODE = "a1b2c3d4e5f6"
PAIR = "exchange_schedule"


def evidence(case="conflict", choice="protect", notice=False, flow="recovery"):
    """Create the four independent artifacts using only checked-in sample data."""
    document = NOTICE if notice else ""
    data = demo.run(case, notice=document)
    accepted = adopt(data, choice)
    data["mode"] = "ist_live"
    source = {k: data["sources"][0][k] for k in ("snapshot", "protocol", "called", "calls")}
    source.update(ist_transport="paired", order_ids=list(ORDERS))
    data["sources"] = [source, deepcopy(source)]
    payloads = {k: {"snapshot": source["snapshot"], k: deepcopy(data["case"][k])}
                for k in ("inventory", "tooling")}
    stages = {k + "_json": json.dumps(v) for k, v in payloads.items()}
    stages.update(case_id=case, notice=document, choice="")
    calls = []

    def exchange(action, response, payload=""):
        args = {"action": action, "code": CODE, "payload": payload}
        calls.append((PAIR, args, response))

    def stage(name, chosen=""):
        params = {**stages, "stage": name, "choice": chosen}
        result = plan(**params)
        calls.append(("machina_plan", params, result))
        return result

    task = {"case_id": case, "notice": notice, "instruction": MARKER}
    exchange("take", {**task, "state": "claimed"})
    hits = [{"content": RULES}] + ([{"content": " ".join(NOTICE.split())}] if notice else [])
    calls.append(("search_kb_machina_rules", {"query": "MX-01 至 MX-08"},
                  {"knowledge_base": "machina_rules", "results": hits}))
    calls.append(("machina_risk", {"signal": "late"}, _risk_result("late")))
    for key, rows in payloads.items():
        calls.append(("lookup_" + key, {"order_ids": list(ORDERS)}, rows))
    for name in ("inspect", "stock", "prepare", "full"):
        stage(name)
    summary = stage("options")["brief"]
    confirmed = {"state": "chosen", "choice": choice}
    if flow == "immediate":
        exchange("offer", confirmed, summary)
    else:
        if flow != "recovery":
            exchange("offer", {"state": "offered"}, summary)
        if flow in ("recovery", "retry"):
            exchange("offer", None, summary)
        if flow == "wait_failure":
            exchange("wait", None)
        else:
            exchange("take", {**task, "state": "chosen"})
        exchange("wait", confirmed)
    receipt = stage("select", choice)["receipt"]
    exchange("finish", {"state": "done"}, receipt)
    return data, deepcopy(data["baseline"]), accepted, calls


def trace(calls, split=False):
    """IST-shaped tool messages, synthetic metadata and deliberately useless prose."""
    rows, turn = [], 1

    def row(role, **values):
        seq = len(rows) + 1
        rows.append({"message_id": f"{MARKER}-{seq}", "turn_id": turn, "timeline_seq": seq,
                     "role": role, "status": "final", "content": MARKER, **values})

    def end():
        row("assistant", metadata={"is_final_iteration": True})

    row("user")
    for i, (name, params, result) in enumerate(calls):
        if (split is True and params.get("action") == "take" and i) or (isinstance(split, set) and i in split):
            end()
            turn += 1
            row("user")
        raw = name
        if name.startswith("lookup_") or name == PAIR:
            raw = "mcp_test_service_" + name + "_1234abcd"
            payload = {"is_error": False, "output_data": result, "structured_content": result,
                       "content": [{"type": "text", "text": json.dumps(result)}]}
        elif name == "search_kb_machina_rules":
            payload = result
        else:
            payload = {"model_name": name, "input_data": params, "output_data": result, "user_id": MARKER}
        key = f"fake-{i}"
        row("assistant", tool_calls=[{"id": key, "function": {"name": raw, "arguments": json.dumps(params)}}])
        if result is None:
            text = "工具执行失败 " + raw + "\n" + json.dumps(params) + "\n" + MARKER
        else:
            text = "工具 " + raw + " 执行完成\n" + json.dumps(payload, ensure_ascii=False)
        row("tool", name=raw, metadata={"tool_call_id": key}, content=text)
    end()
    return rows


class VerifyRunTests(unittest.TestCase):
    def safe(self, summary):
        output = json.dumps(summary, ensure_ascii=False)
        for forbidden in (CODE, MARKER, "turn_id", "tool_call_id", "tool_calls", "user_id",
                          "teacher-fixtures", "mcp_test_service", "input_data", "B1|", "receipt"):
            self.assertNotIn(forbidden, output)

    def reject(self, data, baseline, selected, rows):
        with self.assertRaises(VerificationError) as err:
            verify(data, baseline, selected, rows)
        self.assertIn(str(err.exception), {"workbench", "resources", "trace", "rules",
                                           "options", "selection", "validation"})
        self.safe(str(err.exception))

    def test_all_valid_cases_with_exact_tool_receipts_and_no_conversation_evidence(self):
        for case in ("teacher", "conflict"):
            for notice in (False, True):
                for choice in (("urgent", "stable") if case == "teacher" else ("urgent", "protect", "stable")):
                    with self.subTest(case=case, notice=notice, choice=choice):
                        flow = {"urgent": "immediate", "protect": "recovery", "stable": "retry"}[choice]
                        data, b0, b1, calls = evidence(case, choice, notice, flow)
                        summary = verify(data, b0, b1, trace(calls, split=True))
                        self.safe(summary)
                        self.assertTrue(summary["verified"])
                        self.assertEqual(summary["selected"], choice)
                        self.assertEqual(summary["notice"], notice)
                        self.assertEqual(summary["late_risk"], 0.9401)
                        self.assertEqual(len(summary["knowledge_rules"]), 8)
                        self.assertEqual(summary["inventory_orders"], 4)
                        self.assertEqual(summary["tooling_operations"], 7)
                        self.assertEqual(summary["stages"], ["inspect", "stock", "prepare", "full",
                                                             "options", "select"])
                        self.assertEqual(summary["B1"], summary["candidates"][choice])
                        self.assertEqual(summary["B0"]["makespan"], data["baseline_report"]["metrics"]["makespan"])
                        self.assertEqual(summary["B1"]["urgent_delay"], b1["report"]["metrics"]["urgent_delay"])
                        self.assertEqual(summary["pairing"]["offer_failures"], int(flow != "immediate"))
                        self.assertEqual(summary["pairing"]["recovered"], flow != "immediate")
                        self.assertIsNone(summary["pairing"]["owner_choose_writes"])

    def test_multiple_matching_reads_are_not_multiple_confirmations(self):
        data, b0, b1, calls = evidence()
        calls.insert(-2, deepcopy(calls[-3]))
        summary = verify(data, b0, b1, trace(calls))
        self.assertEqual(summary["pairing"]["chosen_observations"], 2)
        self.assertEqual(summary["pairing"]["distinct_choices"], 1)
        self.assertEqual(summary["pairing"]["select_calls"], 1)
        self.assertEqual(summary["pairing"]["finish_calls"], 1)
        self.assertEqual(summary["B1"]["urgent_delay"], 60)
        self.assertEqual(summary["B1"]["original_delay"], 0)
        calls[-3][2]["choice"] = "urgent"
        self.reject(data, b0, b1, trace(calls))

    def test_continue_after_resources_cannot_skip_a_stage_or_auto_approve(self):
        data, b0, b1, calls = evidence(case="teacher", choice="urgent", flow="immediate")
        summary = verify(data, b0, b1, trace(calls, split={5}))
        self.assertEqual(summary["pairing"]["planning_resumes"], 1)
        self.assertTrue(summary["pairing"]["recovered"])
        self.assertEqual(summary["pairing"]["offer_failures"], 0)
        self.assertEqual(summary["pairing"]["select_calls"], 1)
        self.reject(data, b0, b1, trace(calls[:5] + calls[6:], split={5}))

    def test_lost_claim_requires_successful_same_task_read_before_planning(self):
        data, b0, b1, calls = evidence(flow="immediate")
        failed = (PAIR, deepcopy(calls[0][1]), None)
        rows = trace([failed, *calls], split={1})
        summary = verify(data, b0, b1, rows)
        self.assertTrue(summary["pairing"]["recovered"])
        self.assertEqual(summary["pairing"]["take_failures"], 1)
        self.assertEqual(summary["pairing"]["select_calls"], 1)
        self.reject(data, b0, b1, trace([failed, *calls[1:]]))
        self.reject(data, b0, b1, trace([calls[0], failed, *calls[1:]]))
        failed[1]["code"] = "fedcba987654"
        self.reject(data, b0, b1, trace([failed, *calls]))
        self.safe(summary)

    def test_idempotent_offer_can_only_repeat_the_exact_same_candidates(self):
        data, b0, b1, calls = evidence(flow="immediate")
        calls.insert(-2, deepcopy(calls[-3]))
        summary = verify(data, b0, b1, trace(calls))
        self.assertEqual(summary["pairing"]["offer_attempts"], 2)
        self.assertEqual(summary["pairing"]["distinct_choices"], 1)
        self.assertEqual(summary["pairing"]["select_calls"], 1)
        calls[-3][1]["payload"] += MARKER
        self.reject(data, b0, b1, trace(calls))

    def test_resource_reads_after_recovery_still_require_the_original_snapshot(self):
        data, b0, b1, calls = evidence()
        calls[-2:-2] = deepcopy(calls[3:5])
        summary = verify(data, b0, b1, trace(calls, split=True))
        self.assertEqual(summary["pairing"]["select_calls"], 1)
        calls[-3][2]["snapshot"] = MARKER
        self.reject(data, b0, b1, trace(calls, split=True))

    def test_wait_failure_then_select_and_delayed_finish_in_three_turns(self):
        data, b0, b1, calls = evidence(choice="urgent", flow="wait_failure")
        rows = trace(calls, split={len(calls) - 3, len(calls) - 1})
        summary = verify(data, b0, b1, rows)
        self.assertEqual(summary["pairing"]["wait_failures"], 1)
        self.assertEqual(summary["pairing"]["offer_failures"], 0)
        self.assertEqual(summary["pairing"]["turns"], 3)
        self.assertTrue(summary["pairing"]["recovered"])
        self.assertEqual(summary["pairing"]["select_calls"], 1)
        self.assertEqual(summary["pairing"]["finish_calls"], 1)
        # Even a final assistant message containing the correct receipt is not a finish.
        rows = rows[:-4]
        rows[-1]["content"] = calls[-1][1]["payload"]
        self.reject(data, b0, b1, rows)
        calls.pop(-3)  # Only the failed wait remains.
        self.reject(data, b0, b1, trace(calls))

    def test_every_prerequisite_and_result_is_mandatory(self):
        data, b0, b1, calls = evidence()
        for index, (name, params, _) in enumerate(calls):
            if index and params.get("action") == "take":
                continue  # An extra status read is not required.
            with self.subTest(omitted=params.get("action", params.get("stage", name))):
                self.reject(data, b0, b1, trace(calls[:index] + calls[index + 1:]))

    def test_duplicate_writes_and_wrong_confirmation_cannot_change_scope(self):
        for issue in ("second_failure", "duplicate_select", "duplicate_finish", "owner_choose",
                      "early_select", "wrong_code", "wrong_case", "wrong_notice", "wrong_choice",
                      "wrong_offer", "bad_receipt", "not_finished", "failed_select"):
            with self.subTest(issue=issue):
                data, b0, b1, calls = evidence()
                if issue == "second_failure":
                    calls.insert(-4, calls[-5])
                elif issue == "duplicate_select":
                    calls.insert(-1, calls[-2])
                elif issue == "duplicate_finish":
                    calls.append(calls[-1])
                elif issue == "owner_choose":
                    calls[-3][1].update(action="choose", payload="protect")
                elif issue == "early_select":
                    calls[-3], calls[-2] = calls[-2], calls[-3]
                elif issue == "wrong_code":
                    calls[-1][1]["code"] = "f" * 12
                elif issue == "wrong_case":
                    calls[-4][2]["case_id"] = "teacher"
                elif issue == "wrong_notice":
                    calls[0][2]["notice"] = True
                elif issue == "wrong_choice":
                    calls[-3][2]["choice"] = "stable"
                elif issue == "wrong_offer":
                    calls[-5][1]["payload"] += " "
                elif issue == "bad_receipt":
                    calls[-1][1]["payload"] += " "
                elif issue == "not_finished":
                    calls[-1][2]["state"] = "chosen"
                else:
                    calls[-2] = (*calls[-2][:2], None)
                self.reject(data, b0, b1, trace(calls))

    def test_workbench_and_proof_tampering(self):
        for issue in ("B0", "displayed", "B1", "report", "replay", "stale", "inventory_fetch",
                      "rules", "notice", "risk", "inventory", "tooling", "stage_input", "stage_output",
                      "options", "selected", "select_receipt"):
            with self.subTest(issue=issue):
                data, b0, b1, calls = evidence(notice=True)
                if issue == "B0":
                    b0["operations"][0]["end"] += 1
                elif issue == "displayed":
                    data["candidates"]["stable"]["operations"][-1]["end"] += 1
                elif issue == "B1":
                    b1["plan"]["operations"][-1]["end"] += 1
                elif issue == "report":
                    b1["report"]["metrics"]["urgent_delay"] = 1
                elif issue == "replay":
                    data["mode"] = "replayed_inputs"
                elif issue == "stale":
                    data["sources"][1]["snapshot"] = MARKER
                elif issue == "inventory_fetch":
                    data["sources"][0]["calls"][0]["status"] = 401
                elif issue == "rules":
                    calls[1][2]["results"][0]["content"] = RULES.replace("30 分钟换型", "10 分钟换型")
                elif issue == "notice":
                    calls[1][2]["results"].pop()
                elif issue == "risk":
                    calls[2][2]["risk"] = 0.9401
                elif issue == "inventory":
                    calls[3][2]["inventory"][0]["on_hand"] += 1
                elif issue == "tooling":
                    calls[4][2]["tooling"][0]["approved_version"] = "v99"
                elif issue == "stage_input":
                    calls[5][1]["notice"] = ""
                elif issue == "stage_output":
                    calls[5][2][0]["available"] = 1
                elif issue == "options":
                    calls[-6][2]["candidates"]["urgent"]["report"]["valid"] = False
                elif issue == "selected":
                    calls[-2][2]["report"]["metrics"]["change_count"] += 1
                else:
                    calls[-2][2]["receipt"] += MARKER
                    calls[-1][1]["payload"] += MARKER
                self.reject(data, b0, b1, trace(calls))

    def test_tool_links_order_identity_and_failure_evidence(self):
        data, b0, b1, calls = evidence()
        for issue in ("wrong_link", "duplicate", "turn", "session", "order", "unfinished",
                      "wrong_name", "bad_json", "extra_name", "failure_echo", "mcp_text", "unpaired"):
            with self.subTest(issue=issue):
                rows = trace(calls)
                action = rows[1]["tool_calls"][0]
                if issue == "wrong_link":
                    rows[2]["metadata"]["tool_call_id"] = MARKER
                elif issue == "duplicate":
                    rows[3]["tool_calls"][0]["id"] = action["id"]
                    rows[4]["metadata"]["tool_call_id"] = action["id"]
                elif issue == "turn":
                    rows[2]["turn_id"] = MARKER
                elif issue == "session":
                    rows[0]["session_id"] = "session-a"
                    rows[-1]["session_id"] = "session-b"
                elif issue == "order":
                    rows[2]["timeline_seq"] = rows[1]["timeline_seq"]
                elif issue == "unfinished":
                    rows[-1]["metadata"]["is_final_iteration"] = False
                elif issue == "wrong_name":
                    rows[2]["name"] = PAIR
                elif issue == "bad_json":
                    fn = action["function"]
                    fn["arguments"] = '{"payload":"extra",' + fn["arguments"][1:]
                elif issue == "extra_name":
                    action["function"]["name"] = MARKER
                elif issue == "failure_echo":
                    row = next(r for r in rows if r["content"].startswith("工具执行失败"))
                    row["content"] = row["content"].replace(CODE, MARKER)
                elif issue == "mcp_text":
                    head, raw = rows[2]["content"].split("\n", 1)
                    payload = json.loads(raw)
                    payload["content"][0]["text"] = "{}"
                    rows[2]["content"] = head + "\n" + json.dumps(payload)
                else:
                    rows.pop(2)
                self.reject(data, b0, b1, rows)

    def test_cli_never_discloses_paths_or_conversation_data_even_on_errors(self):
        data, b0, b1, calls = evidence()
        docs = {"options": data, "B0": b0, "B1": b1, "trace": trace(calls)}
        with TemporaryDirectory() as temp:
            prefix = str(Path(temp) / MARKER)

            def invoke(args, expected):
                output, errors = StringIO(), StringIO()
                with redirect_stdout(output), redirect_stderr(errors):
                    self.assertEqual(main(args), expected)
                self.assertEqual(errors.getvalue(), "")
                self.assertEqual(len(output.getvalue().splitlines()), 1)
                summary = json.loads(output.getvalue())
                self.safe(summary)
                return summary

            self.assertEqual(invoke([], 2), {"verified": False, "error": "usage"})
            self.assertEqual(invoke([prefix], 1), {"verified": False, "error": "files"})
            for suffix, value in docs.items():
                Path(prefix + "-" + suffix + ".json").write_text(json.dumps(value), encoding="utf-8")
            self.assertEqual(invoke([prefix], 0), verify_run(prefix))
            path = Path(prefix + "-trace.json")
            path.write_text('{"secret":"' + MARKER + '","secret":0}', encoding="utf-8")
            self.assertEqual(invoke([prefix], 1), {"verified": False, "error": "files"})
            path.write_text(json.dumps(docs["trace"][:-1]), encoding="utf-8")
            self.assertEqual(invoke([prefix], 1), {"verified": False, "error": "trace"})
