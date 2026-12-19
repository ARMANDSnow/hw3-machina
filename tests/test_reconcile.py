"""对照 IST 工具调用与独立重算。仅使用已保存的教学快照。"""

from copy import deepcopy
import json
from pathlib import Path
import unittest

from demo import run
from ist.planner import main
from ist.receipt import selection_receipt
from ist.reconcile import verify_options, verify_selection
from workflow import adopt


NOTICE = (Path(__file__).resolve().parents[1] / "knowledge/notice.txt").read_text(encoding="utf-8")


def tool_call(data, choice=""):
    snapshot = data["sources"][0]["snapshot"]
    args = {k + "_json": json.dumps({"snapshot": snapshot, k: data["case"][k]})
            for k in ("inventory", "tooling")}
    return main(data["case"]["case_id"], "select" if choice else "options",
                **args, choice=choice, notice=(data["notice"] or {}).get("source", ""))


def receipt(data, choice):
    chosen = adopt(data, choice)
    return selection_receipt(chosen["case_id"], data["sources"][0]["snapshot"],
                             data["notice"], choice, chosen["plan"], chosen["report"])


class ReconciliationTests(unittest.TestCase):
    def test_all_cases_and_choices_from_raw_json_and_short_receipts(self):
        for case in ("teacher", "conflict"):
            for notice in ("", NOTICE):
                data = run(case, notice=notice)
                initial = deepcopy(data)
                options = tool_call(data)
                with self.subTest(case=case, notice=bool(notice)):
                    for response in (options, json.dumps(options), options["brief"]):
                        checked = verify_options(data, response)
                        self.assertEqual(checked, data)
                        self.assertIsNot(checked["baseline"], data["baseline"])
                for choice in options["candidates"]:
                    with self.subTest(case=case, notice=bool(notice), choice=choice):
                        raw = tool_call(data, choice)
                        text = receipt(data, choice)
                        self.assertLess(len(text), 500)
                        self.assertEqual(len(text.split("|ops=")[1].split(",")), 7)
                        for response in (raw, json.dumps(raw), text, dict(raw, receipt=text)):
                            selected = verify_selection(data, choice, response)
                            self.assertEqual(selected, adopt(data, choice))
                            self.assertEqual(selected["baseline"], data["baseline"])
                            self.assertTrue(selected["report"]["valid"])
                            self.assertEqual(selected["report"]["frozen"], ["WO101-1", "WO102-1"])
                            selected["plan"]["operations"].clear()
                self.assertEqual(initial, data)

    def test_conflict_costs_and_b0_not_conflated_with_insertion(self):
        data = run("conflict")
        for strategy, urgent, original, changes in [
                ("urgent", 0, 90, 2), ("protect", 60, 0, 1), ("stable", 450, 0, 0)]:
            selected = verify_selection(data, strategy, receipt(data, strategy))
            m = selected["report"]["metrics"]
            self.assertEqual((m["urgent_delay"], m["original_delay"], m["change_count"]),
                             (urgent, original, changes))
        maintenance = run("conflict", notice=NOTICE)
        base = maintenance["baseline_report"]["metrics"]
        self.assertEqual(base["original_delay"], 60)
        choice = verify_selection(maintenance, "protect", receipt(maintenance, "protect"))
        m = choice["report"]["metrics"]
        self.assertEqual((m["urgent_delay"], m["original_delay"]), (120, 60))
        # newly_late 只统计 B0 原单中由按期转为延期的订单。
        self.assertEqual(m["newly_late"], [])

    def test_never_accept_prose_missing_fields_or_unchecked_numbers(self):
        data = run("conflict")
        options = tool_call(data)
        brief = options["brief"]
        for bad in ("已完成", "错误结果\n" + brief, brief + "\n已自动采纳", brief[:90],
                    brief.replace("90 分钟", "91 分钟"), {"brief": brief}, {"status": "selected"},
                    '{"brief":"x","brief":"y"}', [], None):
            with self.subTest(kind=type(bad).__name__), self.assertRaises(ValueError):
                verify_options(data, bad)
        for key in ("brief", "candidate", "time", "strategy", "numeric", "boolean"):
            wrong = deepcopy(options)
            target = wrong["candidates"]["protect"]
            if key == "brief":
                wrong.pop("brief")
            elif key == "candidate":
                wrong["candidates"].pop("stable")
            elif key == "time":
                target["plan"][-1][2] = "D1 07:00"
            elif key == "strategy":
                wrong["recommended"]["strategy"] = "urgent"
            elif key == "numeric":
                target["report"]["original_delay"] = False
            else:
                target["report"]["valid"] = 1
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify_options(data, wrong)

    def test_selection_receipt_binds_case_notice_strategy_snapshot_and_operations(self):
        data = run("conflict")
        text = receipt(data, "stable")
        raw = tool_call(data, "stable")
        other = run("teacher")
        # 这两个案例的 stable 工序与延期数相同，只有完整上下文能区分。
        self.assertEqual(raw["plan"], tool_call(other, "stable")["plan"])
        self.assertIn("case=conflict", text)
        for bad in (receipt(other, "stable"), receipt(run("conflict", notice=NOTICE), "stable"),
                    receipt(data, "protect"), text.replace("teacher-fixtures-v1", "v2"),
                    text.replace("WO104-2", "WO109-2"), text.replace("valid=1", "valid=0"),
                    text.replace("/M1/", "/M4/"), text + "，完成", text[:-1], text[1:],
                    dict(raw, receipt="B1"), {"receipt": text}, {"status": "selected"},
                    tool_call(data, "protect"), dict(raw, strategy="protect"), "已确认采纳 stable"):
            with self.subTest(kind=type(bad).__name__), self.assertRaises(ValueError):
                verify_selection(data, "stable", bad)
        for bad in ("protect", "automatic", "", None):
            with self.assertRaises(ValueError):
                verify_selection(other, bad, raw)

    def test_raw_selection_and_local_tampering(self):
        data = run("conflict")
        raw = tool_call(data, "protect")
        wrong = deepcopy(raw)
        wrong["report"]["metrics"]["urgent_delay"] = 0
        with self.assertRaises(ValueError):
            verify_selection(data, "protect", wrong)
        wrong = deepcopy(raw)
        wrong["plan"].pop()
        with self.assertRaises(ValueError):
            verify_selection(data, "protect", wrong)
        options = tool_call(data)
        for path, value in [
            (("case", "case_id"), "teacher"), (("sources", 1, "snapshot"), "expired"),
            (("sources", 0, "order_ids"), ["WO104"]),
            (("baseline", "operations", 0, "start"), 30), (("notice",), {"version": "v0"}),
            (("stock", 2, "release"), 900), (("ready", 2, "version"), "v0"),
            (("evaluation", "nondominated"), ["urgent"]), (("recommendation", "strategy"), "urgent"),
            (("evaluation", "reports", "protect", "valid"), 1),
            (("case", "tooling", 0, "op_id"), "WO101-2"),
            (("case", "inventory", 0, "order_id"), "WO102"),
        ]:
            bad = deepcopy(data)
            target = bad
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            with self.subTest(path=path), self.assertRaises(ValueError):
                verify_options(bad, options)
            with self.subTest(path=path), self.assertRaises(ValueError):
                verify_selection(bad, "protect", raw)

    def test_sources_from_one_batched_query_preserved(self):
        data = run("conflict")
        # 用一个四单查询的上下文分别重建原单及插单，仍保留同一快照。
        for source in data["sources"]:
            source["order_ids"] = ["WO101", "WO102", "WO103", "WO104"]
        data["mode"] = "ist_live"
        self.assertEqual(verify_options(data, tool_call(data)), data)
