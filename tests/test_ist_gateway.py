"""Exercise the IST chat protocol with in-memory credentials and HTTPX MockTransport."""
from contextlib import contextmanager
import json
import unittest
from unittest.mock import patch
from uuid import UUID

import httpx

from ist import gateway


BASE = "https://ist.example.test/backend/api/v1"
SETTINGS = {"gateway": BASE, "agent_id": "factory-agent"}
AGENT = "/agents/config-agents/factory-agent"
SESSIONS = "/agents/config-sessions"
SESSION = SESSIONS + "/chat-1"
ADMIT = AGENT + "/chat/admit"
TIMELINE = SESSION + "/timeline"
REFRESH = "/auth/refresh"
CHAT = {"session_id": "chat-1", "agent_id": "factory-agent"}
PROMPT = "交期冲突，列出候选并等待确认"
CHOICE = "计划员确认保护承诺，choice=protect"


def turn(number=1, **answer):
    shared = {"turn_id": f"turn-{number}", "session_id": "chat-1"}
    user = dict(shared, role="user", message_id=f"user-{number}",
                content=PROMPT if number == 1 else CHOICE)
    reply = dict(shared, role="assistant", root_message_id=user["message_id"],
                 message_id=f"reply-{number}", status="completed",
                 content="候选方案" if number == 1 else "已采纳保护承诺")
    return [user, {**reply, **answer}]


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.account = {"gateway": BASE, "user_id": "student", "access_token": "dummy-access",
                        "refresh_token": "dummy-refresh"}
        self.replies, self.requests, self.events, self.saved = [], [], [], []
        client = httpx.Client

        def local_client(**kwargs):
            self.assertFalse(kwargs["trust_env"])
            self.assertFalse(kwargs["follow_redirects"])
            return client(transport=httpx.MockTransport(self.respond), **kwargs)

        # No test opens an IST session file, makes an external request, or waits on wall time.
        for mock in (patch.multiple(gateway.login, session_info=self.load, save_session=self.save),
                     patch.object(gateway.httpx, "Client", local_client),
                     patch.object(gateway, "time")):
            mock.start()
            self.addCleanup(mock.stop)
        gateway.time.monotonic.return_value = 0
        self.chat = gateway.Gateway(SETTINGS)

    def tearDown(self):
        self.assertEqual(self.replies, [], "Expected IST calls never made")
        self.check_public(" ".join(self.events))

    def load(self, url):
        self.assertEqual(url, BASE)
        return dict(self.account)

    def save(self, url, data):
        self.assertEqual(url, BASE)
        self.saved.append(dict(data))
        self.account = dict(data)

    def enqueue(self, path, body=None, status=200):
        self.replies.append((path, body, status))

    def respond(self, request):
        self.assertTrue(self.replies, f"Unexpected request {request.method} {request.url}")
        path, reply, status = self.replies.pop(0)
        self.assertEqual(str(request.url), BASE + path)
        method = "POST" if path in (ADMIT, SESSIONS, REFRESH) else "GET"
        self.assertEqual(request.method, method)
        data = json.loads(request.content) if request.content else None
        self.requests.append((path, data))
        if path == REFRESH:
            self.assertNotIn("Authorization", request.headers)
            self.assertEqual(data, {"refresh_token": self.account["refresh_token"]})
        else:
            self.assertEqual(request.headers["Authorization"], "Bearer " + self.account["access_token"])
            self.assertEqual(request.headers["X-User-Id"], self.account["user_id"])
        if method == "GET":
            self.assertIsNone(data)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, bytes):
            return httpx.Response(status, content=reply)
        return httpx.Response(status, json=reply)

    def check_public(self, text):
        for private in ("dummy-access", "dummy-refresh", "dummy-private", BASE, PROMPT, CHOICE):
            self.assertNotIn(private, text)

    @contextmanager
    def error(self, code, step=None):
        with self.assertRaises(gateway.LiveError) as caught:
            yield
        self.assertEqual(caught.exception.code, code)
        if step:
            self.assertEqual(caught.exception.step, step)
        self.check_public(str(caught.exception))
        self.assertEqual(self.replies, [])

    def create(self):
        self.enqueue(AGENT, {"id": "factory-agent", "project_id": "project-1"})
        self.enqueue(SESSIONS, CHAT)

    def accepted(self, number, **overrides):
        self.enqueue(ADMIT, {"accepted": True, "item_id": f"item-{number}",
                             "message_id": f"user-{number}", **CHAT, **overrides})

    def first_turn(self):
        self.create()
        self.accepted(1)
        self.enqueue(TIMELINE, turn())
        return self.chat.ask(PROMPT, self.events.append)

    def test_one_session_two_turns_distinct_messages_no_stale_reply(self):
        self.assertEqual(self.first_turn().text, "候选方案")
        self.enqueue(SESSION, CHAT)
        self.accepted(2)
        self.enqueue(TIMELINE, turn())  # Second prompt has not reached the timeline yet.
        self.enqueue(TIMELINE, turn() + turn(2)[:1])
        self.enqueue(TIMELINE, turn() + turn(2, status="final"))
        answer = self.chat.ask(CHOICE, self.events.append)
        self.assertEqual(answer.text, "已采纳保护承诺")
        self.assertEqual(gateway.time.sleep.call_count, 2)
        self.assertEqual(self.requests[1], (SESSIONS, {"agent_id": SETTINGS["agent_id"],
                                                       "project_id": "project-1", "name": self.chat.name}))
        inputs = [data for path, data in self.requests if path == ADMIT]
        self.assertEqual(len(inputs), 2)
        for data, prompt in zip(inputs, (PROMPT, CHOICE)):
            self.assertEqual(data["session_id"], "chat-1")
            self.assertEqual(data["input"], prompt)
            self.assertEqual(data["message_content"], prompt)
            self.assertEqual(data["mode"], "queue")
            self.assertTrue(data["client_message_id"])
        self.assertNotEqual(inputs[0]["client_message_id"], inputs[1]["client_message_id"])

    def test_only_completed_recognized_tools_emit_once_and_in_order(self):
        calls = [{"tool_name": "search_kb_machina_rules", "status": "completed"},
                 {"function": {"name": "machina_risk"}, "status": "success"},
                 {"name": "lookup_inventory", "status": "completed", "result": "dummy-private"},
                 {"function_name": "lookup_tooling", "status": "success"},
                 {"name": "machina_plan", "status": "completed"},
                 {"name": "dummy-private", "status": "completed"},
                 {"name": "machina_plan", "status": "failed"}]
        self.create()
        self.accepted(1)
        self.enqueue(TIMELINE, turn(status="running", content="dummy-private",
                                    tool_calls=calls[:2] + [dict(calls[2], status="running")]))
        self.enqueue(TIMELINE, turn(status="running", tool_calls=calls))
        self.enqueue(TIMELINE, turn(status="success", content="  结论  ", tool_calls=calls))
        answer = self.chat.ask(PROMPT, self.events.append)
        self.assertEqual(answer.text, "结论")
        self.assertEqual(answer.calls, calls)
        self.check_public(repr(answer))
        progress = [msg for msg in self.events if msg.startswith("IST 记录")]
        self.assertEqual(len(progress), 5)
        for event, kind in zip(progress, ("知识库", "智能模型", "库存", "MCP", "机理模型")):
            self.assertIn(kind, event)

    def test_recover_read_only_timeline_and_export_without_resending(self):
        self.create()
        self.accepted(1)
        self.enqueue(TIMELINE, httpx.ReadTimeout("dummy-private"))
        self.enqueue(TIMELINE, turn())
        self.enqueue(SESSION + "/messages/export", status=503)
        self.enqueue(SESSION + "/messages/export", turn())
        self.chat.full_records = True
        with patch("ist.transcript.transcript_turn", return_value=gateway.Turn("候选方案", [])):
            self.assertEqual(self.chat.ask(PROMPT, self.events.append).text, "候选方案")
        self.assertEqual(sum(path == ADMIT for path, _ in self.requests), 1)
        self.assertEqual(sum("不会重发" in message for message in self.events), 2)

    def test_fail_after_two_timeline_retries(self):
        self.create()
        self.accepted(1)
        for _ in range(3):
            self.enqueue(TIMELINE, status=504)
        with self.error("timeout"):
            self.chat.ask(PROMPT, self.events.append)
        self.assertEqual(sum(path == ADMIT for path, _ in self.requests), 1)

    def test_require_unchanged_prior_tool_results_before_and_after_confirmation(self):
        first = turn()
        first.insert(1, dict(role="tool", content="原始结果", metadata={"tool_call_id": "call-1"}))
        self.chat.session_id = CHAT["session_id"]
        self.chat.history = [{"user-1"}]
        self.chat._prior_digest = self.chat._digest(first)
        self.chat._check_history(first)
        self.chat._check_history(first + turn(2), {"user-2"})
        for i in range(len(first)):
            changed = first.copy()
            changed[i] = dict(changed[i], content="changed")
            with self.error("proof", "prior_turn"):
                self.chat._check_history(changed)
            with self.error("proof", "prior_turn"):
                self.chat._check_history(changed + turn(2), {"user-2"})
        with self.error("proof", "interleaved"):
            self.chat._check_history(first + turn(2))
        self.chat.full_records = True
        self.enqueue(SESSION, CHAT)
        self.enqueue(SESSION + "/messages/export", changed)
        with self.error("proof", "prior_turn"):
            self.chat.ask(CHOICE, self.events.append)
        self.assertFalse(any(path == ADMIT for path, _ in self.requests))

    def test_client_message_id_links_reply_when_admit_omits_server_id(self):
        self.create()
        self.enqueue(ADMIT, {"accepted": True, "item_id": "queued", **CHAT})
        fixed = UUID(int=1)
        link = "machina-" + fixed.hex
        user, reply = turn()
        self.enqueue(TIMELINE, [dict(user, message_id=link), dict(reply, root_message_id=link)])
        with patch.object(gateway, "uuid4", return_value=fixed):
            self.assertEqual(self.chat.ask(PROMPT, self.events.append).text, "候选方案")
        self.assertEqual(self.requests[2][1]["client_message_id"], link)

    def test_reject_wrong_context_before_accepting_choice(self):
        self.first_turn()
        for mismatch in ({"agent_id": "other-agent"}, {"session_id": "other-chat"}):
            with self.subTest(mismatch=mismatch), self.error("proof", "session"):
                self.enqueue(SESSION, {**CHAT, **mismatch})
                self.chat.ask(CHOICE, self.events.append)
        self.account["user_id"] = "another-student"
        with self.error("login"):
            self.chat.ask(CHOICE, self.events.append)
        self.assertEqual(sum(path == ADMIT for path, _ in self.requests), 1)

    def test_reject_wrong_agent_session_and_admission(self):
        self.enqueue(AGENT, {"id": "wrong-agent", "project_id": "project-1"})
        with self.error("config", "agent"):
            self.chat.ask(PROMPT, self.events.append)
        self.enqueue(AGENT, {"project_id": "project-1", "id": "factory-agent"})
        self.enqueue(SESSIONS, {**CHAT, "agent_id": "other-agent"})
        with self.error("agent", "create_session"):
            self.chat.ask(PROMPT, self.events.append)
        for changes, code, step in (({"accepted": False}, "agent", "admit"),
                                    ({"item_id": ""}, "agent", "admit"),
                                    ({"session_id": "another-chat"}, "proof", "admit_session")):
            with self.subTest(changes=changes), self.error(code, step):
                self.create()
                self.accepted(1, **changes)
                gateway.Gateway(SETTINGS).ask(PROMPT, self.events.append)

    def test_reject_tampering_interleaved_inputs_and_multiple_answers(self):
        user, reply = turn(2)
        extra = dict(user, message_id="other-user", content="other")
        cases = [("duplicate", [user, user, reply]),
                 ("message", [dict(user, content="changed"), reply]),
                 ("message", [dict(user, session_id="other-chat"), reply]),
                 ("interleaved", [user, extra, reply]),
                 ("interleaved", [user, reply, extra]),
                 ("multiple_answers", [user, reply, reply]),
                 ("session", [user, dict(reply, session_id="other-chat")]),
                 ("root_message", [user, dict(reply, root_message_id="user-1")]),
                 ("turn", [user, dict(reply, turn_id="turn-1")])]
        for reason, rows in cases:
            with self.subTest(reason=reason), self.error("proof", reason):
                gateway._current(turn() + rows, {"user-2"}, CHOICE, "chat-1")

    def test_terminal_failure_malformed_or_empty_result_cannot_become_success(self):
        cases = [("response", turn(status=s)) for s in ("failed", "error", "cancelled", "interrupted")]
        cases += [("response", turn(error="dummy-private")), ("no_answer", turn(content=" ")),
                  ("calls", turn(tool_calls="invalid")), ("timeline", {"rows": []}),
                  ("timeline", [None])]
        for step, rows in cases:
            with self.subTest(step=step), self.error("agent", step):
                self.create()
                self.accepted(1)
                self.enqueue(TIMELINE, rows)
                gateway.Gateway(SETTINGS).ask(PROMPT, self.events.append)

    def test_deadline_does_not_reissue_a_choice_with_unknown_outcome(self):
        self.first_turn()
        self.enqueue(SESSION, CHAT)
        self.accepted(2)
        self.enqueue(TIMELINE, turn() + turn(2, status="running"))
        gateway.time.monotonic.side_effect = [0, 1, 500]
        with self.error("timeout", "timeline"):
            self.chat.ask(CHOICE, self.events.append)
        self.assertEqual(sum(path == ADMIT for path, _ in self.requests), 2)

    def test_expired_read_only_requests_refresh_before_and_after_single_choice(self):
        self.first_turn()
        self.enqueue(SESSION, status=401)
        self.enqueue(REFRESH, {"access_token": "dummy-access-2", "refresh_token": "dummy-refresh-2"})
        self.enqueue(SESSION, CHAT)
        self.accepted(2)
        self.enqueue(TIMELINE, status=401)
        self.enqueue(REFRESH, {"access_token": "dummy-access-3"})
        self.enqueue(TIMELINE, turn() + turn(2))
        self.assertEqual(self.chat.ask(CHOICE, self.events.append).text, "已采纳保护承诺")
        self.assertEqual(len(self.saved), 2)
        self.assertEqual(self.account["refresh_token"], "dummy-refresh-2")
        self.assertEqual(self.account["access_token"], "dummy-access-3")
        self.assertEqual([d["input"] for path, d in self.requests if path == ADMIT], [PROMPT, CHOICE])

    def test_never_retry_a_choice_on_expiry_timeout_or_transport_error(self):
        for code, status, response in (("login", 401, None), ("login", 403, None),
                                       ("timeout", 504, None), ("network", 503, None),
                                       ("timeout", 200, httpx.ReadTimeout("dummy-private")),
                                       ("network", 200, httpx.ConnectError("dummy-private"))):
            with self.subTest(status=status, code=code):
                self.chat = gateway.Gateway(SETTINGS)
                self.first_turn()
                self.enqueue(SESSION, CHAT)
                self.enqueue(ADMIT, response, status)
                with self.error(code):
                    self.chat.ask(CHOICE, self.events.append)
                self.assertEqual(self.requests[-1][1]["input"], CHOICE)
        self.assertFalse(self.saved)

    def test_refresh_rejects_account_swap_and_only_retries_get_once(self):
        self.enqueue(AGENT, status=401)
        self.enqueue(REFRESH, {"access_token": "dummy-access-2", "user_id": "other-student"})
        with self.error("login"):
            self.chat.api.request(AGENT)
        self.assertFalse(self.saved)
        self.enqueue(AGENT, status=401)
        self.enqueue(REFRESH, {"access_token": "dummy-access-2"})
        self.enqueue(AGENT, status=401)
        with self.error("login"):
            self.chat.api.request(AGENT)
        self.assertEqual(len(self.saved), 1)

    def test_concurrent_refresh_reuses_newer_login_instead_of_overwriting_it(self):
        expired = dict(self.account)
        self.account["access_token"] = "dummy-access-2"
        self.chat.api._refresh(expired)
        self.assertFalse(self.requests)
        self.assertFalse(self.saved)
        self.enqueue(AGENT, {"id": "factory-agent"})
        self.assertEqual(self.chat.api.request(AGENT)["id"], "factory-agent")

    def test_refresh_response_does_not_overwrite_a_more_recent_terminal_login(self):
        for account in ("student", "another-student"):
            with self.subTest(account=account):
                self.account.update(user_id="student", access_token="dummy-access")
                old = dict(self.account)
                def switched(*_):
                    self.account.update(user_id=account, access_token="new-session")
                    return 200, {"access_token": "refresh-in-flight"}
                with patch.object(self.chat.api, "_send", side_effect=switched):
                    if account == "student":
                        self.chat.api._refresh(old)
                    else:
                        with self.error("login"):
                            self.chat.api._refresh(old)
                self.assertEqual(self.account["access_token"], "new-session")
                self.assertFalse(self.saved)

    def test_missing_refresh_or_save_failure_stops_before_retry(self):
        self.enqueue(AGENT, status=401)
        self.enqueue(REFRESH, {"access_token": "dummy-access-2"})
        with patch.object(gateway.login, "save_session", side_effect=OSError("dummy-private")):
            with self.error("login"):
                self.chat.api.request(AGENT)
        self.account.pop("refresh_token")
        self.enqueue(AGENT, status=401)
        with self.error("login"):
            self.chat.api.request(AGENT)
        self.assertFalse(self.saved)

    def test_bad_payload_status_and_credentials_are_sanitized(self):
        for status, data, code, step in ((400, {"detail": "dummy-private"}, "agent", "400"),
                                         (408, None, "timeout", "408"),
                                         (200, b"dummy-private", "agent", "format"),
                                         (200, b"x" * 12_000_001, "agent", "response_size")):
            with self.subTest(status=status, step=step), self.error(code, step):
                self.enqueue(AGENT, data, status)
                self.chat.api.request(AGENT)
        with patch.object(gateway.login, "session_info", side_effect=ValueError("dummy-private")):
            with self.error("login"):
                gateway.Gateway(SETTINGS)


if __name__ == "__main__":
    unittest.main()
