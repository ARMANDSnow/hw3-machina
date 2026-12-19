"""Offline A2A 0.3 protocol tests. No network, accounts or deployed URLs."""
import json
import unittest
from unittest.mock import patch

import httpx

import demo
from ist.a2a import A2A, A2AError
from ist.planner import main
from ist.reconcile import verify_options, verify_selection
from workflow import adopt


CARD = "https://agent.test/.well-known/agent-card.json"
RPC = "https://agent.test/rpc"


def card(**changes):
    return {"name": "测试", "description": "教学调度", "version": "1.0",
            "protocolVersion": "0.3.0", "capabilities": {}, "skills": [], "url": RPC,
            "defaultInputModes": ["text/plain"], "defaultOutputModes": ["text/plain"], **changes}


def message(text, **changes):
    return {"kind": "message", "messageId": "reply-" + text[:8], "role": "agent",
            "parts": [{"kind": "text", "text": text}], **changes}


def task(state, **changes):
    return {"kind": "task", "contextId": "run", "id": "ticket",
            "status": {"state": state}, **changes}


class A2ATests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.sent = []
        self.events = []
        self.responses = []
        self.card = card()
        client = httpx.Client
        mock_client = patch("ist.a2a.httpx.Client", side_effect=lambda **kw: client(
            transport=httpx.MockTransport(self.handle), **kw))
        mock_client.start()
        self.addCleanup(mock_client.stop)
        delay = patch("ist.a2a.time.sleep")
        delay.start()
        self.addCleanup(delay.stop)

    def handle(self, request):
        self.requests.append(request)
        self.assertNotIn("authorization", request.headers)
        if request.method == "GET":
            self.assertEqual(str(request.url), CARD)
            return self.card if isinstance(self.card, httpx.Response) else httpx.Response(200, json=self.card)
        self.assertEqual(str(request.url), RPC)
        data = json.loads(request.content)
        self.sent.append(data)
        self.assertEqual(data["jsonrpc"], "2.0")
        reply = self.responses.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        if callable(reply):
            return reply(data)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": data["id"], "result": reply})

    def ask(self, session, instruction="教学排程"):
        return session.ask(instruction, self.events.append)

    def failure(self, code, session=None):
        with self.assertRaises(A2AError) as cm:
            self.ask(session or A2A(CARD))
        self.assertEqual(cm.exception.code, code)
        self.assertNotIn("private", str(cm.exception) + str(self.events))

    def test_three_explicit_choices_on_same_task_with_real_local_receipts(self):
        result = demo.run("conflict")
        event = {"snapshot": result["sources"][0]["snapshot"]}
        args = {key + "_json": json.dumps({**event, key: result["case"][key]})
                for key in ("inventory", "tooling")}
        options = main("conflict", "options", **args)
        for choice in ("urgent", "protect", "stable"):
            with self.subTest(choice=choice):
                selected = main("conflict", "select", choice=choice, **args)
                session = A2A(CARD)
                self.responses = [
                    task("submitted"), task("working"),
                    task("input-required", status={"state": "input-required",
                         "message": message(options["brief"], contextId="run", taskId="ticket")}),
                    task("completed", artifacts=[{"artifactId": "B1",
                         "parts": message(selected["receipt"])["parts"]}]),
                    message("下一轮", contextId="run"),
                ]
                options_reply = self.ask(session, "列出可行方案")
                checked = verify_options(result, options_reply)
                self.assertEqual(checked["status"], "awaiting_choice")
                self.assertEqual(len(self.responses), 2)
                self.assertEqual(session.context_id, "run")
                receipt = self.ask(session, choice)
                self.assertEqual(verify_selection(checked, choice, receipt), adopt(result, choice))
                self.assertEqual(self.ask(session), "下一轮")
                first, poll1, poll2, accept, after = self.sent[-5:]
                self.assertEqual(len({r["id"] for r in self.sent}), len(self.sent))
                for poll in (poll1, poll2):
                    self.assertEqual(poll["method"], "tasks/get")
                    self.assertEqual(poll["params"]["id"], "ticket")
                self.assertEqual(first["method"], "message/send")
                self.assertTrue(first["params"]["configuration"]["blocking"])
                start = first["params"]["message"]
                self.assertEqual(start["role"], "user")
                self.assertNotIn("contextId", start)
                self.assertNotIn("taskId", start)
                confirm = accept["params"]["message"]
                self.assertEqual(confirm["contextId"], "run")
                self.assertEqual(confirm["taskId"], "ticket")
                self.assertNotEqual(start["messageId"], confirm["messageId"])
                self.assertEqual(confirm["parts"], [{"kind": "text", "text": choice}])
                self.assertNotIn("taskId", after["params"]["message"])
                self.assertEqual(after["params"]["message"]["contextId"], "run")
        self.assertEqual(sum(req.method == "GET" for req in self.requests), 3)

    def test_explicit_same_origin_jsonrpc_alternate_and_message_context(self):
        self.card = card(url="https://agent.test:443/rest", preferredTransport="HTTP+JSON",
                         additionalInterfaces=[{"transport": "JSONRPC", "url": RPC}])
        self.responses = [message("  文本\n", contextId="first"),
                          message("错单", contextId="other"), message("已确认", contextId="first")]
        session = A2A(CARD)
        self.assertEqual(self.requests, [])
        self.assertEqual(self.ask(session), "  文本\n")
        self.failure("proof", session)
        self.assertEqual(self.ask(session), "已确认")
        self.assertEqual(self.sent[-1]["params"]["message"]["contextId"], "first")

    def test_message_must_be_new_and_identify_the_current_conversation(self):
        session = A2A(CARD)
        self.responses = [message("欠缺上下文"),
                          message("等待选择", contextId="first"),
                          message("等待选择", contextId="first"),
                          message("欠缺上下文"),
                          message("确认", contextId="first")]
        self.failure("proof", session)
        self.assertIsNone(session.context_id)
        self.assertEqual(self.ask(session), "等待选择")
        self.failure("proof", session)
        self.failure("proof", session)
        self.assertEqual(self.ask(session), "确认")
        self.assertEqual(self.sent[-1]["params"]["message"]["contextId"], "first")

    def test_bad_urls_and_unsupported_cards_never_receive_business_data(self):
        for value in ("", None, "/relative", "file:///abc", "strange://agent.test",
                      "https://user@agent.test", CARD + "?s=private", CARD + "#part",
                      "https://agent.test:77777", "https://agent.test\\@other.test"):
            with self.subTest(value=value), self.assertRaises(A2AError) as err:
                A2A(value)
            self.assertEqual(err.exception.code, "config")
        self.assertFalse(self.requests)
        for value in ([], {}, card(protocolVersion="1.0"), card(url="https://other.test"),
                      card(url="http://agent.test"), card(url="https://agent.test:8443"),
                      card(url=RPC + "?s=private"), card(preferredTransport="GRPC"),
                      card(preferredTransport="GRPC", additionalInterfaces=[
                          {"transport": "JSONRPC", "url": "https://other.test"}]),
                      card(defaultInputModes=["image/png"]), card(security=[{"auth": []}]),
                      card(capabilities={"extensions": [{"required": True}]}),
                      httpx.Response(302, headers={"Location": "https://other.test"}),
                      httpx.Response(200, text="private")):
            self.card = value
            with self.subTest(value=value):
                self.failure("config")
        self.assertEqual(self.sent, [])

    def test_transport_errors_are_sanitized_without_message_send_retries(self):
        for response, code in [
            (httpx.ReadTimeout("private"), "timeout"), (httpx.ConnectError("private"), "network"),
            (httpx.Response(503), "network"), (httpx.Response(401), "config"),
            (httpx.Response(307, headers={"Location": "https://other.test"}), "config"),
            (httpx.Response(200, text="private"), "proof"),
            (httpx.Response(200, json={"jsonrpc": "2.0", "id": "wrong", "result": message("X")}), "proof"),
            (lambda r: httpx.Response(200, json={"jsonrpc": "2.0", "id": r["id"],
                                                 "error": {"message": "private"}}), "agent"),
            (lambda r: httpx.Response(200, json={"jsonrpc": "2.0", "id": r["id"], "error": {},
                                                 "result": message("X")}), "proof"),
            (lambda r: httpx.Response(200, text='{"id":"bad","id":"' + r["id"] +
                '","jsonrpc":"2.0","result":' + json.dumps(message("X")) + '}'), "proof"),
        ]:
            with self.subTest(code=code):
                self.responses = [response]
                count = len(self.sent)
                self.failure(code)
                self.assertEqual(len(self.sent), count + 1)

    def test_incomplete_or_inconsistent_responses_do_not_supply_receipts(self):
        for invalid in (None, [], {}, message("X", role="user", contextId="run"),
                        message("X", messageId="", contextId="run"),
                        message("X", contextId="run", parts=[{"kind": "data", "data": {"answer": "X"}}]),
                        message(" ", contextId="run"), task("invalid"), task("completed", history=[message("X")]),
                        task("input-required", contextId=""), task("completed", id=""),
                        task("completed", status={"state": "completed",
                                                  "message": message("X", taskId="wrong")}),
                        task("completed", artifacts=[{"artifactId": "a", "parts": message("A")["parts"]},
                                                    {"artifactId": "b", "parts": message("B")["parts"]}])):
            with self.subTest(invalid=invalid):
                self.responses = [invalid]
                self.failure("proof")
        for state in ("failed", "canceled", "rejected", "auth-required"):
            self.responses = [task(state)]
            self.failure("config" if state == "auth-required" else "agent")

    def test_bad_poll_or_selection_cannot_replace_pending_task(self):
        for wrong in (task("working", contextId="other"), task("working", id="other"), message("X")):
            with self.subTest(wrong=wrong):
                self.responses = [task("working"), wrong]
                self.failure("proof")
        session = A2A(CARD)
        self.responses = [
            task("input-required", status={"state": "input-required", "message": message("请确认")}),
            task("completed", id="other", status={"state": "completed", "message": message("错单")}),
            task("completed", status={"state": "completed", "message": message("正确")}),
            task("completed", status={"state": "completed", "message": message("旧结果")}),
        ]
        self.assertEqual(self.ask(session), "请确认")
        self.failure("proof", session)
        self.assertEqual(self.ask(session), "正确")
        self.assertEqual(self.sent[-1]["params"]["message"]["taskId"], "ticket")
        self.failure("proof", session)

    def test_stalled_task_only_polls_for_a_bounded_period(self):
        self.responses = [task("working")] * 200
        self.failure("timeout")
        self.assertEqual(sum(r["method"] == "message/send" for r in self.sent), 1)
        self.assertGreater(len(self.sent), 1)
        self.assertLess(len(self.sent), 200)
