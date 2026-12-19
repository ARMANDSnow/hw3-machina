"""Exercise the real loopback HTTP boundary with deterministic stand-ins for IST."""
import concurrent.futures
from http.client import HTTPConnection
import json
import re
import threading
import time
import unittest
from unittest.mock import patch

import demo
from web import live
from web.live import create_server
from workflow import adopt, baseline_step, propose


NOTICE = (demo.ROOT / "knowledge/notice.txt").read_text(encoding="utf-8")


class Session:
    def run(self, case_id, notice, instruction, emit):
        emit("正在核对教学快照。")
        self.candidates = demo.run(case_id, notice=NOTICE if notice else None)
        self.candidates["mode"] = "ist_live"
        return self.candidates

    def select(self, choice, emit):
        emit("正在独立校验 B1。")
        return adopt(self.candidates, choice)


class PendingPair(Session):
    def __init__(self, deadline):
        self.pair_deadline = deadline
        self.closed = threading.Event()
        self.choices = []

    def close_pair(self):
        self.closed.set()

    def select(self, choice, emit):
        self.choices.append(choice)
        return super().select(choice, emit)


class PairExpiryTests(unittest.TestCase):
    """Exercise the run manager without a listening socket or real credentials."""
    body = {"case_id": "conflict", "notice": False, "instruction": ""}

    def settled(self, runs, uid):
        limit = time.monotonic() + 3
        while time.monotonic() < limit:
            record = runs.snapshot(uid)
            if record["status"] not in ("running", "selecting"):
                return record
            time.sleep(.005)
        self.fail("run did not settle")

    def test_failed_resource_read_and_uncertain_write_have_different_messages(self):
        from ist.gateway import LiveError
        for step, explanation in (("tools", "查询库存与工装超时"), ("pair", "等待 IST 响应超时")):
            with self.subTest(step=step):
                class Unavailable(PendingPair):
                    def select(self, choice, emit):
                        self.choices.append(choice)
                        raise LiveError("timeout", step)

                pair = Unavailable(time.monotonic() + 60)
                runs = live.Runs(lambda: pair, None)
                uid = runs.start(self.body)["run_id"]
                self.assertEqual(self.settled(runs, uid)["status"], "awaiting_choice")
                runs.select(uid, {"choice": "protect"})
                record = self.settled(runs, uid)
                self.assertEqual(record["status"], "failed")
                self.assertIn(explanation, record["error"])
                self.assertEqual("尚未向 IST 提交" in record["error"], step == "tools")
                self.assertIsNone(record["selection"])
                self.assertEqual(pair.choices, ["protect"])
                self.assertTrue(pair.closed.is_set())

    def test_idle_pair_is_closed_by_timer_and_keeps_the_unconfirmed_plan(self):
        session = PendingPair(time.monotonic() + .1)
        runs = live.Runs(lambda: session, None)
        uid = runs.start(self.body)["run_id"]
        self.assertTrue(session.closed.wait(3))  # No status reads or further actions required.
        record = runs.snapshot(uid)
        self.assertEqual(record["status"], "failed")
        self.assertIn("过期", record["error"])
        self.assertIsNotNone(record["result"]["baseline"])
        self.assertIsNone(record["selection"])
        self.assertFalse(runs.sessions)
        self.assertFalse(runs.timers)

    @patch.object(live, "Timer")
    @patch.object(live, "monotonic", return_value=100)
    def test_expiry_blocks_late_acceptance_and_leaves_direct_sessions_usable(self, clock, timer):
        pair = PendingPair(101)
        runs = live.Runs(iter((pair, Session())).__next__, None)
        uid = runs.start(self.body)["run_id"]
        self.assertEqual(self.settled(runs, uid)["status"], "awaiting_choice")
        direct = runs.start(self.body)["run_id"]
        self.assertEqual(self.settled(runs, direct)["status"], "awaiting_choice")
        self.assertEqual(timer.call_count, 1)
        self.assertEqual(timer.call_args.args[0], 1)
        clock.return_value = 101
        with self.assertRaises(live.RequestError) as err:
            runs.select(uid, {"choice": "urgent"})
        self.assertEqual(err.exception.status, 409)
        self.assertTrue(pair.closed.is_set())
        self.assertFalse(pair.choices)
        self.assertEqual(runs.snapshot(uid)["status"], "failed")
        runs.select(direct, {"choice": "protect"})
        self.assertEqual(self.settled(runs, direct)["status"], "selected")

    @patch.object(live, "MAX_RUNS", 1)
    @patch.object(live, "Timer")
    @patch.object(live, "monotonic", return_value=100)
    def test_abandoned_pair_does_not_exhaust_capacity(self, clock, timer):
        pair = PendingPair(150)
        runs = live.Runs(iter((pair, Session())).__next__, None)
        uid = runs.start(self.body)["run_id"]
        self.assertEqual(self.settled(runs, uid)["status"], "awaiting_choice")
        clock.return_value = 151
        fresh = runs.start(self.body)["run_id"]
        self.assertNotIn(uid, runs.records)
        self.assertTrue(pair.closed.is_set())
        timer.return_value.cancel.assert_called_once()
        self.assertEqual(self.settled(runs, fresh)["status"], "awaiting_choice")

    @patch.object(live, "Timer")
    @patch.object(live, "monotonic", return_value=100)
    def test_selected_pair_cancels_expiry_and_late_timer_cannot_change_b1(self, clock, timer):
        pair = PendingPair(150)
        runs = live.Runs(lambda: pair, None)
        uid = runs.start(self.body)["run_id"]
        self.assertEqual(self.settled(runs, uid)["status"], "awaiting_choice")
        runs.select(uid, {"choice": "protect"})
        self.assertTrue(pair.closed.wait(3))
        done = self.settled(runs, uid)
        self.assertEqual(done["status"], "selected")
        timer.return_value.cancel.assert_called_once()
        clock.return_value = 151
        timer.call_args.args[1]()
        self.assertEqual(runs.snapshot(uid), done)
        with self.assertRaises(live.RequestError):
            runs.select(uid, {"choice": "urgent"})
        self.assertEqual(pair.choices, ["protect"])

    def test_failed_workbench_verification_also_closes_pair_without_debug_details(self):
        class Invalid(PendingPair):
            def run(self, case_id, notice, instruction, emit):
                for directory in ("Users", "home"):
                    emit(f"local /{directory}/private")
                data = super().run(case_id, notice, instruction, emit)
                data["status"] = "selected"
                return data

            def close_pair(self):
                super().close_pair()
                raise OSError("private")

        pair = Invalid(time.monotonic() + 30)
        runs = live.Runs(lambda: pair, None)
        uid = runs.start(self.body)["run_id"]
        record = self.settled(runs, uid)
        self.assertEqual(record["status"], "failed")
        self.assertNotIn("private", repr(record))
        self.assertTrue(pair.closed.is_set())
        self.assertFalse(runs.timers)


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.factory = Session
        self.ready = True
        server = create_server(0, lambda: self.factory(), readiness=lambda: self.ready)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)
        self.host, self.port = server.server_address
        self.origin = f"http://{self.host}:{self.port}"
        self.assertEqual(self.host, "127.0.0.1")
        status, page, headers = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.page, self.headers = page, headers
        self.token = re.search(r'<meta name="machina-csrf" content="([^"]+)">', page)[1]

    def request(self, method, path, body=None, **headers):
        connection = HTTPConnection(self.host, self.port, timeout=5)
        try:
            if isinstance(body, dict):
                body = json.dumps(body, ensure_ascii=False).encode()
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read().decode()
            value = json.loads(raw) if response.headers.get_content_type() == "application/json" else raw
            return response.status, value, response.headers
        finally:
            connection.close()

    def post(self, path, body, **extra):
        headers = {"Origin": self.origin, "Content-Type": "application/json; charset=UTF-8",
                   "X-Machina-CSRF": self.token}
        return self.request("POST", path, body, **{**headers, **extra})[:2]

    def start(self, case_id="conflict", notice=False, instruction="请模拟一次紧急插单"):
        status, result = self.post("/api/runs", dict(case_id=case_id, notice=notice, instruction=instruction))
        self.assertEqual(status, 202, result)
        self.assertEqual(result["status"], "running")
        return "/api/runs/" + result["run_id"]

    def wait(self, path, expected="awaiting_choice"):
        deadline = time.monotonic() + 5
        while True:
            code, record, _ = self.request("GET", path)
            self.assertEqual(code, 200)
            if record["status"] not in ("running", "selecting") or time.monotonic() >= deadline:
                self.assertEqual(record["status"], expected, record["error"])
                return record
            time.sleep(0.01)

    def test_local_html_only_and_no_cross_site_calls(self):
        policy = self.headers["Content-Security-Policy"]
        self.assertIn("frame-ancestors 'none'", policy)
        self.assertIn("connect-src 'self'", policy)
        nonce = re.search(r"script-src 'nonce-([^']+)'", policy)[1]
        self.assertIn(f'<script nonce="{nonce}">', self.page)
        self.assertEqual(self.headers["Cache-Control"], "no-store")
        self.assertEqual(self.headers["Referrer-Policy"], "same-origin")
        self.assertNotIn("Access-Control-Allow-Origin", self.headers)
        self.assertEqual(self.request("GET", "/api/health")[1], dict(ready=True, error=None))
        self.assertEqual(self.request("GET", "/api/health", Origin=self.origin)[0], 200)
        for path in ("/.env", "/web/live.py", "/../README.md", "/api/runs", "/?token=x",
                     "/api/runs/" + "a" * 32, "https://example.org/"):
            self.assertEqual(self.request("GET", path, Host=f"{self.host}:{self.port}")[0], 404)
        for headers in ({"Host": "malicious.invalid"}, {"Origin": "https://example.org"},
                        {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.request("GET", "/", **headers)[0], 403)
        body = dict(case_id="teacher", notice=False, instruction="")
        for bad in ({"Origin": "null"}, {"Origin": self.origin + ".example.org"},
                    {"X-Machina-CSRF": "wrong"}, {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.post("/api/runs", body, **bad)[0], 403)
        self.assertEqual(self.request("POST", "/api/runs", body, Origin=self.origin)[0], 403)
        self.assertEqual(self.request("POST", "/api/runs", body, **{"X-Machina-CSRF": self.token})[0], 403)
        self.assertEqual(self.request("OPTIONS", "/api/runs")[0], 501)

    def test_strict_input_and_no_arbitrary_upstream(self):
        valid = dict(case_id="teacher", notice=False, instruction="")
        for body in (b"{", b"[]", b'{"case_id":"teacher","case_id":"conflict","notice":false,"instruction":""}',
                     {**valid, "url": "https://example.org/"}, {**valid, "notice": 1},
                     {**valid, "instruction": "a" * 801}, {**valid, "instruction": "\0"},
                     {**valid, "case_id": "health"}, {**valid, "instruction": None}, {}):
            self.assertEqual(self.post("/api/runs", body)[0], 400)
        self.assertEqual(self.post("/api/runs", valid, **{"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.post("/api/runs", b" " * 16385)[0], 413)
        self.assertEqual(self.post("/api/runs", valid, **{"Transfer-Encoding": "identity"})[0], 400)
        self.assertEqual(self.post("/api/runs/" + "d" * 32 + "/select", {"choice": "urgent"})[0], 404)
        self.assertEqual(self.post("/api/runs", {**valid, "instruction": "铣" * 800})[0], 202)

    def test_conflict_each_choice_is_verified_and_b0_is_retained(self):
        for choice, original, urgent, changes in (("urgent", 90, 0, 2), ("protect", 0, 60, 1),
                                                    ("stable", 0, 450, 0)):
            with self.subTest(choice=choice):
                path = self.start()
                pending = self.wait(path)
                self.assertEqual(pending["case_id"], "conflict")
                self.assertFalse(pending["notice"])
                self.assertIsNone(pending["choice"])
                self.assertIsNone(pending["selection"])
                self.assertIsNone(pending["error"])
                self.assertEqual(pending["events"][0]["message"], "正在核对教学快照。")
                self.assertIn("at", pending["events"][0])
                self.assertNotIn("instruction", pending)
                result = pending["result"]
                self.assertEqual(result["mode"], "ist_live")
                self.assertEqual(result["evaluation"]["nondominated"], ["urgent", "protect", "stable"])
                status, body = self.post(path + "/select", {"choice": choice})
                self.assertEqual((status, body["status"]), (202, "selecting"))
                final = self.wait(path, "selected")
                self.assertEqual(final["choice"], choice)
                self.assertEqual(final["result"], result)
                self.assertEqual(final["selection"], adopt(result, choice))
                metrics = final["selection"]["report"]["metrics"]
                self.assertEqual([metrics[k] for k in ("original_delay", "urgent_delay", "change_count")],
                                 [original, urgent, changes])
                self.assertEqual(self.post(path + "/select", {"choice": choice})[0], 409)

    def test_maintenance_disallows_merged_candidate(self):
        path = self.start("teacher", True)
        pending = self.wait(path)
        self.assertTrue(pending["notice"])
        self.assertEqual(pending["result"]["notice"]["removed_minutes"], 60)
        for body, error in (({"choice": "protect"}, 409), ({"choice": "unknown"}, 400),
                            ({"choice": "urgent", "plan": {}}, 400), ({"choice": []}, 400)):
            self.assertEqual(self.post(path + "/select", body)[0], error)
        self.assertEqual(self.post(path + "/select", {"choice": "urgent"})[0], 202)
        report = self.wait(path, "selected")["selection"]["report"]
        self.assertEqual(report["metrics"]["order_end"]["WO104"], 570)
        self.assertEqual(report["frozen"], ["WO101-1", "WO102-1"])

    def test_parallel_runs_and_concurrent_selections(self):
        release = threading.Event()
        self.addCleanup(release.set)
        calls = []

        class Slow(Session):
            def run(self, case_id, notice, instruction, emit):
                if case_id == "teacher":
                    release.wait(5)
                return super().run(case_id, notice, instruction, emit)

            def select(self, choice, emit):
                calls.append(choice)
                release.wait(5)
                return super().select(choice, emit)

        self.factory = Slow
        first = self.start("teacher", True)
        second = self.start("conflict")
        self.assertNotEqual(first, second)
        self.assertEqual(self.wait(second)["result"]["case"]["case_id"], "conflict")
        self.assertEqual(self.request("GET", first)[1]["status"], "running")
        self.assertEqual(self.post(first + "/select", {"choice": "urgent"})[0], 409)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            codes = list(pool.map(lambda c: self.post(second + "/select", {"choice": c})[0],
                                  ("urgent", "urgent", "protect", "stable")))
        self.assertEqual(sorted(codes), [202, 409, 409, 409])
        self.assertEqual(self.request("GET", second)[1]["status"], "selecting")
        self.assertIn(self.request("GET", second)[1]["choice"], ("urgent", "stable", "protect"))
        release.set()
        done = self.wait(second, "selected")
        self.assertEqual(calls, [done["selection"]["strategy"]])
        self.assertEqual(self.wait(first)["result"]["case"]["case_id"], "teacher")

    def test_unavailable_adapter_and_no_exposed_credentials(self):
        self.ready = False
        health = self.request("GET", "/api/health")[1]
        self.assertFalse(health["ready"])
        self.assertEqual(self.post("/api/runs", dict(case_id="teacher", notice=False, instruction=""))[0], 503)
        self.ready = True

        class Unsafe(Session):
            def run(self, case_id, notice, instruction, emit):
                emit("Authorization: Bearer private-value")
                data = super().run(case_id, notice, instruction, emit)
                data["upstream_session"] = "private-value"
                data["sources"][0].update(api_key="private-value", headers={"Cookie": "private-value"},
                                          base_url="https://private-value.example")
                return data

            def select(self, choice, emit):
                exc = ValueError("debug private-value")
                exc.code = "snapshot"
                raise exc

        self.factory = Unsafe
        path = self.start()
        pending = self.wait(path)
        self.assertNotIn("private-value", repr(pending))
        self.assertEqual(self.post(path + "/select", {"choice": "urgent"})[0], 202)
        final = self.wait(path, "failed")
        self.assertIn("快照", final["error"])
        self.assertEqual(final["choice"], "urgent")
        self.assertNotIn("private-value", repr(final))
        self.assertEqual(final["result"], pending["result"])
        self.assertIsNone(final["selection"])

    def test_rejects_stale_or_modified_result_and_keeps_original_selection_input(self):
        class Tampered(Session):
            def run(self, case_id, notice, instruction, emit):
                data = super().run(case_id, notice, instruction, emit)
                if instruction == "offline":
                    data["mode"] = "replayed_inputs"
                if instruction == "case":
                    data["case"]["case_id"] = "teacher"
                if instruction == "notice":
                    data["notice"] = {"notice_id": "MX-N01", "version": "v1"}
                if instruction == "tampered":
                    data["evaluation"]["reports"]["urgent"]["metrics"]["change_count"] += 1
                if instruction == "wrong_type":
                    data["evaluation"]["reports"]["urgent"]["valid"] = 1
                if instruction == "error":
                    raise ValueError("debug private-value")
                return data

            def select(self, choice, emit):
                wrong = super().select("stable", emit)
                self.candidates["baseline"]["operations"].clear()
                return wrong

        self.factory = Tampered
        for action in ("offline", "case", "notice", "tampered", "wrong_type", "error"):
            failed = self.wait(self.start(instruction=action), "failed")
            self.assertNotIn("private-value", repr(failed))
            self.assertIsNone(failed["result"])
        path = self.start()
        before = self.wait(path)
        self.assertEqual(self.post(path + "/select", {"choice": "urgent"})[0], 202)
        failed = self.wait(path, "failed")
        self.assertEqual(before["result"], failed["result"])
        self.assertIsNone(failed["selection"])

    def test_blocked_has_no_choice(self):
        class Blocked(Session):
            def run(self, case_id, notice, instruction, emit):
                initial = baseline_step(case_id, demo.inputs("teacher"))
                initial["case"]["event"]["order"].update(due=121, hard_due=True)
                result = propose(initial, demo.inputs("urgent"))
                return {**result, "mode": "ist_live"}

        self.factory = Blocked
        path = self.start("teacher")
        self.assertFalse(self.wait(path, "blocked")["result"]["evaluation"]["nondominated"])
        self.assertEqual(self.post(path + "/select", {"choice": "stable"})[0], 409)
