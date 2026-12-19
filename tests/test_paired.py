"""MockTransport only. Neither the browser nor a deployed MCP is contacted."""
import asyncio
import json
import unittest
from unittest.mock import patch

import httpx

import demo
from ist import live, paired
from ist.gateway import LiveError
from ist.planner import _brief, main as plan
from ist.receipt import selection_receipt
from ist.reconcile import verify_options, verify_selection
from services.pairing import Pairing
from workflow import adopt


URL = "https://tools.test"
TOKEN = "synthetic-test-only"


class PairedTests(unittest.TestCase):
    def setUp(self):
        self.events, self.requests, self.actions, self.queue = [], [], [], []
        self.overrides = {}
        self.exchange = None
        self.now = 0
        self.clock = self.enterContext(patch.object(paired, "time"))
        self.clock.monotonic.side_effect = lambda: self.now
        self.clock.sleep.side_effect = self.advance
        client = httpx.Client
        self.enterContext(patch.object(paired.httpx, "Client", side_effect=lambda **kw: client(
            transport=httpx.MockTransport(self.handle), **kw)))

    def advance(self, seconds):
        self.now += seconds

    def handle(self, request):
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url), URL + "/mcp")
        self.assertEqual(request.headers["authorization"], "Bearer " + TOKEN)
        self.assertIn("text/event-stream", request.headers["accept"])
        owner = request.headers["x-machina-owner"]
        self.assertRegex(owner, r"^[0-9a-f]{64}$")
        self.assertNotIn(owner, request.content.decode())
        self.assertNotIn(TOKEN, request.content.decode())
        data = json.loads(request.content)
        self.requests.append((request, data))
        self.assertEqual(data["jsonrpc"], "2.0")
        name, params = data["method"], data["params"]
        if name == "initialize":
            self.assertEqual(params["protocolVersion"], "2025-11-25")
            result = {"protocolVersion": "2025-06-18", "capabilities": {},
                      "serverInfo": {"name": "fake", "version": "1"}}
        else:
            self.assertEqual(request.headers["MCP-Protocol-Version"], "2025-06-18")
            if name == "notifications/initialized":
                self.assertNotIn("id", data)
                return httpx.Response(202)
            if name == "tools/list":
                result = {"tools": [{"name": "exchange_schedule"}]}
            else:
                self.assertEqual(name, "tools/call")
                self.assertEqual(params["name"], "exchange_schedule")
                args = params["arguments"]
                self.assertEqual(set(args), {"action", "code", "payload"})
                self.assertTrue(all(isinstance(v, str) for v in args.values()))
                self.assertRegex(args["code"], r"^[0-9a-f]{12}$")
                name = args["action"]
                self.actions.append(name)
                if name in ("status", "close"):
                    self.assertEqual(args["payload"], "")
                if self.exchange is not None:
                    result = self.exchange(args, owner)
                elif name == "status":
                    result = self.queue.pop(0) if self.queue else {"state": "open"}
                elif name == "choose":
                    result = {"state": "chosen", "choice": args["payload"]}
                else:
                    result = {"state": {"open": "open", "close": "closed"}[name]}
                result = {"isError": False, "structuredContent": result}
        result = self.overrides.get(name, result)
        if isinstance(result, Exception):
            raise result
        if isinstance(result, httpx.Response):
            return result
        if callable(result):
            return result(data)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": data["id"], "result": result})

    def propose(self, session, instruction=""):
        return session.propose("conflict", False, instruction, self.events.append)

    def fails(self, code, method, *args):
        with self.assertRaises(LiveError) as cm:
            method(*args)
        self.assertEqual(cm.exception.code, code)
        visible = str(cm.exception) + str(self.events)
        self.assertNotIn("private", visible)
        self.assertNotIn(TOKEN, visible)
        self.assertNotIn(URL, visible)
        self.assertNotRegex(visible, r"[0-9a-f]{64}")

    def test_two_rounds_stop_for_a_human_and_preserve_exact_business_receipts(self):
        notice = (demo.ROOT / "knowledge/notice.txt").read_text(encoding="utf-8")
        owners, codes = set(), set()
        for choice in ("urgent", "protect", "stable"):
            with self.subTest(choice=choice):
                self.events.clear()
                self.actions.clear()
                self.requests.clear()
                data = demo.run("conflict", notice=notice if choice == "protect" else "")
                options = _brief(data)
                accepted = adopt(data, choice)
                receipt = selection_receipt("conflict", data["sources"][0]["snapshot"], data["notice"],
                                            choice, accepted["plan"], accepted["report"])
                self.queue = [{"state": "open"}, {"state": "claimed"}, {"state": "claimed"},
                              {"state": "offered", "options": options}]
                session = paired.Paired(URL + "/", TOKEN)
                self.assertFalse(self.requests)
                supplied = session.propose("conflict", bool(data["notice"]), "关注 WO102", self.events.append)
                self.assertEqual(supplied, options)
                self.assertEqual(verify_options(data, supplied)["status"], "awaiting_choice")
                self.assertEqual(self.actions, ["open"] + ["status"] * 4)
                self.assertEqual([r["method"] for _, r in self.requests[:3]],
                                 ["initialize", "notifications/initialized", "tools/list"])
                args = self.requests[3][1]["params"]["arguments"]
                self.assertEqual(json.loads(args["payload"]), {"case_id": "conflict",
                                 "notice": bool(data["notice"]), "instruction": "关注 WO102"})
                self.assertEqual(self.events[0], "IST 配对码 " + args["code"])
                self.assertEqual(sum("已认领" in line for line in self.events), 1)
                self.advance(500)  # The planner's pause is outside the two RPC round budgets.
                self.queue = [{"state": "chosen", "options": options, "choice": choice},
                              {"state": "done", "options": options, "choice": choice, "receipt": receipt}]
                proof = session.select(choice, self.events.append)
                self.assertEqual(proof, receipt)
                self.assertEqual(verify_selection(data, choice, proof), accepted)
                self.assertTrue(any("同一 IST 对话" in line for line in self.events))
                self.assertEqual(self.actions[-4:], ["choose", "status", "status", "close"])
                self.assertEqual(self.requests[-4][1]["params"]["arguments"]["payload"], choice)
                owner = self.requests[0][0].headers["x-machina-owner"]
                self.assertTrue(all(r.headers["x-machina-owner"] == owner for r, _ in self.requests))
                self.assertEqual({r["params"]["arguments"]["code"] for _, r in self.requests[3:]},
                                 {args["code"]})
                ids = [r["id"] for _, r in self.requests if "id" in r]
                self.assertEqual(len(set(ids)), len(ids))
                owners.add(owner)
                codes.add(args["code"])
                self.fails("invalid", session.select, choice, self.events.append)
                session.close()
                self.assertEqual(self.actions.count("choose"), 1)
                self.assertEqual(self.actions.count("close"), 1)
        self.assertEqual((len(owners), len(codes)), (3, 3))
        self.assertEqual({c.args for c in self.clock.sleep.call_args_list}, {(2,)})

    def test_explicit_close_and_text_content_fallback(self):
        text = "  原文换行\n"
        self.overrides["status"] = {"content": [{"type": "text", "text": json.dumps(
            {"state": "offered", "options": text})}]}
        instance = paired.Paired(URL, TOKEN)
        self.fails("invalid", instance.select, "urgent", self.events.append)
        self.assertEqual(self.propose(instance), text)
        self.fails("invalid", self.propose, instance)
        self.fails("invalid", instance.select, "invalid", self.events.append)
        self.assertEqual(self.actions, ["open", "status"])
        instance.close()
        instance.close()
        self.fails("invalid", instance.select, "urgent", self.events.append)
        self.assertEqual(self.actions, ["open", "status", "close"])

    def test_live_session_and_real_pairing_with_in_process_partner(self):
        """Exercise the actual mailbox, planner and acceptance check on all ten paths."""
        original, event = demo.inputs("teacher"), demo.inputs("urgent")
        source = {key: original[key] + event[key] for key in ("inventory", "tooling")}
        snapshot = original["evidence"]["snapshot"]
        args = {k + "_json": json.dumps({"snapshot": snapshot, k: v}) for k, v in source.items()}
        source["evidence"] = {"snapshot": snapshot, "order_ids": list(live.ORDERS)}
        settings = {"transport": "paired", "tools_url": URL}
        self.enterContext(patch.object(live, "_settings", return_value=settings))
        self.enterContext(patch.object(live, "_token", return_value=TOKEN))
        self.enterContext(patch.object(live, "_inputs", return_value=source))
        box, pending = Pairing(), None
        runner = self.enterContext(asyncio.Runner())

        async def exchange(request, owner):
            nonlocal pending
            code = request["code"]
            if request["action"] == "status":
                job = await box.exchange("status", code, owner=owner)
                if job["state"] == "open":
                    taken = await box.exchange("take", code)
                    self.assertEqual(taken, {"state": "claimed", "case_id": case, "notice": bool(notice),
                                             "instruction": "关注 WO102"})
                elif job["state"] == "claimed":
                    summary = plan(case, "options", **args, notice=notice)["brief"]
                    pending = asyncio.create_task(box.exchange("offer", code, summary))
                    await asyncio.sleep(0)  # Publish the offer while waiting for a human decision.
                elif job["state"] == "chosen":
                    self.assertEqual(await pending, {"state": "chosen", "choice": choice})
                    result = plan(case, "select", **args, notice=notice, choice=choice)
                    await box.exchange("finish", code, result["receipt"])
            return await box.exchange(**request, owner=owner)

        self.exchange = lambda request, owner: runner.run(exchange(request, owner))
        for case in ("teacher", "conflict"):
            for notice in ("", (demo.ROOT / "knowledge/notice.txt").read_text(encoding="utf-8")):
                reference = demo.run(case, notice=notice)
                for choice in reference["evaluation"]["nondominated"]:
                    with self.subTest(case=case, notice=bool(notice), choice=choice):
                        self.actions.clear()
                        session = live.LiveSession()
                        opened_at = self.now
                        data = session.run(case, bool(notice), "关注 WO102", self.events.append)
                        self.assertEqual(session.pair_deadline, opened_at + paired.PAIR_SECONDS)
                        self.assertEqual(data["status"], "awaiting_choice")
                        self.assertFalse(pending.done())
                        self.assertNotIn("choose", self.actions)
                        self.assertEqual(session.select(choice, self.events.append), adopt(reference, choice))
                        self.assertEqual(self.actions, ["open", "status", "status", "choose", "status", "close"])

    def test_bad_configuration_or_private_input_never_leaves_the_workbench(self):
        for url in ("", None, "http://tools.test", "https://user@tools.test", URL + "?q=value",
                    URL + "#x", "https://tools.test:99999"):
            with self.subTest(url=url):
                self.fails("config", paired.Paired, url, TOKEN)
        for token in (None, "", "x\nheader", "中"):
            self.fails("config", paired.Paired, URL, token)
        for instruction in (TOKEN, URL, "Authorization: private", "密码=mock", "\0", "\ud800", "工" * 801):
            self.fails("invalid", self.propose, paired.Paired(URL, TOKEN), instruction)
        session = paired.Paired(URL, TOKEN)
        self.fails("invalid", session.propose, "other", False, "", self.events.append)
        self.fails("invalid", session.propose, "teacher", 1, "", self.events.append)
        self.assertEqual(self.requests, [])

    def test_failed_handshake_never_opens_a_pair_or_exposes_the_code(self):
        for step, reply, code in (
            ("initialize", httpx.Response(307, headers={"Location": "https://other.test"}), "config"),
            ("initialize", httpx.Response(401), "config"),
            ("initialize", httpx.ConnectError("private"), "network"),
            ("initialize", httpx.Response(200, text="private"), "proof"),
            ("initialize", httpx.Response(200, json={"id": True, "jsonrpc": "2.0", "result": {}}), "proof"),
            ("initialize", {"protocolVersion": "unknown"}, "config"),
            ("tools/list", {"tools": [{"name": "other"}]}, "config"),
        ):
            with self.subTest(step=step, code=code):
                self.overrides = {step: reply}
                self.fails(code, self.propose, paired.Paired(URL, TOKEN))
        self.assertFalse(self.actions)
        self.assertFalse(self.events)

    def test_open_errors_are_sanitized_without_retry_and_cleanup_cannot_hide_the_failure(self):
        for reply, code in (
            (httpx.ReadTimeout("private"), "timeout"),
            (httpx.Response(503), "network"),
            ({"isError": True, "content": [{"type": "text", "text": "private"}]}, "agent"),
            ({"structuredContent": {"state": "claimed"}}, "proof"),
            ({"content": [{"type": "text", "text": '{"state":"open","state":"open"}'}]}, "proof"),
            (lambda r: httpx.Response(200, json={"id": r["id"], "jsonrpc": "2.0",
                                                 "error": {"message": "private"}}), "agent"),
            (lambda r: httpx.Response(200, json={"id": r["id"] + 1, "jsonrpc": "2.0",
                                                 "result": {}}), "proof"),
        ):
            with self.subTest(code=code):
                self.actions.clear()
                self.overrides = {"open": reply, "close": httpx.ReadTimeout("private")}
                self.fails(code, self.propose, paired.Paired(URL, TOKEN))
                self.assertEqual(self.actions, ["open", "close"])
                self.assertFalse(self.events)

    def test_transient_protocol_failure_can_reconnect_before_open_exactly_once(self):
        def fail_once(_):
            self.overrides.pop("tools/list")
            raise httpx.ReadTimeout("private")
        self.overrides["tools/list"] = fail_once
        self.queue = [{"state": "offered", "options": "brief"}]
        session = paired.Paired(URL, TOKEN)
        self.assertEqual(self.propose(session), "brief")
        self.assertEqual(sum(data["method"] == "initialize" for _, data in self.requests), 2)
        self.assertEqual(self.actions, ["open", "status"])
        self.assertTrue(any("已恢复教学接口连接" in e for e in self.events))
        session.close()

    def test_misrouted_or_impossible_status_cannot_skip_the_planner(self):
        for status in ([{"state": "claimed"}, {"state": "open"}], [{"state": "offered", "options": ""}],
                       [{"state": "done", "receipt": "private"}], [{"state": "chosen", "choice": "urgent"}],
                       [{"state": "offered", "options": "private", "choice": "stable"}],
                       [{"state": "offered", "options": "private", "code": "other"}]):
            with self.subTest(status=status):
                self.actions.clear()
                self.queue = list(status)
                self.fails("proof", self.propose, paired.Paired(URL, TOKEN))
                self.assertEqual(self.actions[-1], "close")
                self.assertNotIn("choose", self.actions)

    def test_changed_choice_missing_receipt_or_timeout_never_reissues_choose(self):
        done = {"state": "done", "choice": "stable", "receipt": "private"}
        for override, final, code in (
            (httpx.ReadTimeout("private"), {"state": "offered", "options": "proposal"}, "timeout"),
            (httpx.ReadTimeout("private"), done, "proof"),
            (httpx.ConnectError("private"), {**done, "options": "other"}, "proof"),
            (httpx.ConnectError("private"), {**done, "options": "proposal", "choice": "urgent"}, "proof"),
            ({"structuredContent": {"state": "chosen", "choice": "protect"}}, done, "proof"),
            (None, {**done, "choice": "urgent"}, "proof"),
            (None, {**done, "receipt": None}, "proof"),
            (None, {**done, "state": "chosen"}, "proof"),
            (None, {**done, "options": "other"}, "proof"),
            (None, {"state": "offered", "options": "proposal"}, "proof"),
        ):
            with self.subTest(code=code, final=final):
                self.actions.clear()
                self.overrides = {"choose": override} if override else {}
                self.queue = [{"state": "offered", "options": "proposal"}, final]
                session = paired.Paired(URL, TOKEN)
                self.propose(session)
                self.fails(code, session.select, "stable", self.events.append)
                self.fails("invalid", session.select, "stable", self.events.append)
                self.assertEqual(self.actions.count("choose"), 1)
                self.assertEqual(self.actions.count("close"), 1)

    def test_lost_choose_response_recovers_by_status_only_with_original_options_and_choice(self):
        data = demo.run("conflict")
        accepted = adopt(data, "protect")
        receipt = selection_receipt("conflict", data["sources"][0]["snapshot"], data["notice"],
                                    "protect", accepted["plan"], accepted["report"])
        offer = {"state": "offered", "options": _brief(data)}
        chosen = {**offer, "state": "chosen", "choice": "protect"}
        done = {**chosen, "state": "done", "receipt": receipt}
        for error, reads in ((httpx.ReadTimeout("private"), [chosen, done]),
                             (httpx.ConnectError("private"), [done]),
                             (httpx.Response(503), [chosen, done])):
            with self.subTest(error=type(error).__name__):
                self.actions.clear()
                self.events.clear()
                self.overrides = {"choose": error}
                self.queue = [offer, *reads]
                session = paired.Paired(URL, TOKEN)
                self.propose(session)
                result = session.select("protect", self.events.append)
                self.assertEqual(verify_selection(data, "protect", result), accepted)
                self.assertEqual(self.actions, ["open", "status", "choose"] + ["status"] * len(reads) + ["close"])
                self.assertTrue(any("只读查询已核实" in e for e in self.events))
                self.fails("invalid", session.select, "protect", self.events.append)
                self.assertEqual(self.actions.count("choose"), 1)

    def test_absolute_expiry_covers_the_human_pause_and_the_final_poll(self):
        self.assertEqual(paired.PAIR_SECONDS, 900)
        for remaining in (0, 1):
            with self.subTest(remaining=remaining):
                self.actions.clear()
                self.queue = [{"state": "offered", "options": "proposal"}]
                session = paired.Paired(URL, TOKEN)
                self.propose(session)
                self.now = session.expires_at - remaining
                self.fails("expired", session.select, "protect", self.events.append)
                self.assertEqual(self.actions, ["open", "status"] + ["choose"] * remaining)
                self.assertEqual(self.now, session.expires_at)
                self.assertIsNone(session._client)
                self.assertIsNone(session._token)

    def test_only_status_reads_are_retried_after_a_transient_network_error(self):
        transient = iter([httpx.ReadTimeout("network"), {"state":"offered", "options":"brief"},
                          httpx.ConnectError("network"),
                          {"state":"done", "choice":"protect", "receipt":"receipt"}])
        def exchange(args, owner):
            if args["action"] == "status":
                value = next(transient)
                if isinstance(value, Exception):
                    raise value
                return value
            return {"open": {"state":"open"}, "choose": {"state":"chosen", "choice":"protect"},
                    "close":{"state":"closed"}}[args["action"]]
        self.exchange = exchange
        session = paired.Paired(URL, TOKEN)
        self.assertEqual(session.propose("conflict", False, "", self.events.append), "brief")
        self.assertEqual(session.select("protect", self.events.append), "receipt")
        self.assertEqual(self.actions, ["open", "status", "status", "choose", "status", "status", "close"])

    def test_tunnel_interruption_keeps_the_original_pair_and_never_replays_a_choice(self):
        session = paired.Paired(URL, TOKEN)
        calls = []
        def exchange(args, owner):
            calls.append((args["code"], owner))
            if args["action"] == "status":
                if self.now < 112 or 125 < self.now < 235:
                    raise httpx.ReadTimeout("private")
                if self.now < 125:
                    return {"state":"offered", "options":"same proposal"}
                return {"state":"done", "choice":"protect", "receipt":"receipt"}
            if args["action"] == "choose":
                self.now = 126
                return {"state":"chosen", "choice":"protect"}
            return {"state":{"open":"open","close":"closed"}[args["action"]]}
        self.exchange = exchange
        self.assertEqual(self.propose(session), "same proposal")
        self.assertEqual(session.select("protect", self.events.append), "receipt")
        self.assertEqual(len(set(calls)), 1)
        self.assertEqual([a for a in self.actions if a != "status"], ["open", "choose", "close"])
        self.assertEqual(sum("恢复教学接口连接" in e for e in self.events), 2)
        self.assertEqual(sum("正在重查" in e for e in self.events), 2)
        self.assertLess(self.actions.count("status"), 30)
        self.assertLess(self.now, 250)

    def test_unavailable_relay_stops_at_the_existing_deadline(self):
        self.overrides["status"] = httpx.Response(530)
        self.fails("timeout", self.propose, paired.Paired(URL, TOKEN))
        self.assertEqual(self.now, paired.ROUND_SECONDS)
        self.assertLess(self.actions.count("status"), 35)
        self.assertEqual([a for a in self.actions if a != "status"], ["open", "close"])

    def test_each_round_stops_at_six_minutes_without_sleeping_in_the_test(self):
        self.fails("timeout", self.propose, paired.Paired(URL, TOKEN))
        self.assertEqual(self.now, 360)
        self.assertEqual(self.actions.count("open"), 1)
        self.assertEqual(self.actions.count("close"), 1)
        self.queue = [{"state": "offered", "options": "proposal"}] + [
            {"state": "chosen", "choice": "urgent"}] * 181
        session = paired.Paired(URL, TOKEN)
        self.propose(session)
        before = self.now
        self.fails("timeout", session.select, "urgent", self.events.append)
        self.assertEqual(self.now - before, 360)
        self.assertEqual(self.actions.count("choose"), 1)
        self.assertEqual(self.actions.count("close"), 2)
