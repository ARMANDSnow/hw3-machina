"""Local, same-origin workbench. Start in hw3 with python3 -m web.live --port 8767.

Only the adapter (ist.live.LiveSession) knows how to contact IST. Every run owns
one adapter instance, including the later explicit selection. Never expose a
generic proxy, configuration files or upstream error bodies to the browser.
"""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
from threading import Lock, Thread, Timer
from time import monotonic

from validation import compare
from workflow import adopt


INDEX = Path(__file__).with_name("index.html")
RUN_PATH = re.compile(r"/api/runs/([a-f0-9]{32})(/select)?")
UNAVAILABLE = "IST 会话尚未就绪。请在本机运行「登录智铣.command」，完成后点「重新检查服务」。"
ERRORS = {
    "config": UNAVAILABLE,
    "login": "IST 会话已失效或账户未获授权，请运行「登录智铣.command」后重新排程。",
    "network": "暂时无法连接 IST 或教学接口，请检查网络后重新运行。",
    "timeout": "等待 IST 响应超时，请复核平台状态后重新运行。",
    "expired": "本次 IST 配对已过期，请重新运行并使用新配对码。",
    "agent": "IST 智能体调用未完成，请检查平台运行记录。",
    "proof": "IST 回执未通过独立校验，请核对平台记录后重新运行。",
    "snapshot": "资源快照已变化，请重新生成完整计划。",
    "invalid": "指令超出当前教学案例的支持范围，请修改指令后再试。",
}
TOOL_ERRORS = {
    "timeout": "查询库存与工装超时，请检查教学接口后重新运行。",
    "network": "库存与工装服务暂时不可达，请恢复连接后重新运行。",
    "config": "教学接口未接受当前配置，请核对教学服务地址和授权。",
    "agent": "教学接口拒绝了资源查询，请检查库存与工装服务。",
    "snapshot": "库存与工装数据不完整或版本不一致，请重新获取。",
}
MAX_BODY = 16384
MAX_RUNS = 64
RESULT_FIELDS = frozenset({
    "case", "inspections", "notice", "stock", "ready", "baseline", "baseline_report",
    "sources", "status", "candidates", "evaluation", "recommendation", "mode",
})
# The adapter emits short public activity descriptions, never raw tool output.
_PRIVATE = re.compile(
    r"(?i)https?://|bearer\s|\bsk-[a-z0-9_-]+|authorization|(?:api[_-]?key|token|cookie|"
    r"secret|password|x-machina-key)\s*[:=]|traceback|/(?:Users|home)/|[a-zA-Z0-9_-]{40,}"
)
_PRIVATE_KEY = re.compile(
    r"(?i)authorization|password|credential|cookie|token|secret|api[_-]?key|machina[_-]?key|"
    r"headers?|base_url|private_key|traceback|debug|raw_response"
)


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _public(value):
    """Drop private transport metadata before storing a public snapshot."""
    if isinstance(value, dict):
        return {k: _public(v) for k, v in value.items() if not _PRIVATE_KEY.search(k)}
    if isinstance(value, (list, tuple)):
        return [_public(v) for v in value]
    if isinstance(value, str) and _PRIVATE.search(value):
        return "已隐藏连接信息"
    return value


def _json(value, *, canonical=False):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=canonical,
                      separators=(",", ":")).encode()


def _matches(left, right):
    # Ordinary Python equality treats 0 as False and 1 as True.
    return _json(left, canonical=True) == _json(right, canonical=True)


def _unique_keys(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("ambiguous fields")
    return data


def _verified_result(data, case_id, notice):
    # Do not allow a cached offline record to masquerade as a live result.
    data = _public({k: v for k, v in data.items() if k in RESULT_FIELDS})
    if data["mode"] != "ist_live" or data["case"]["case_id"] != case_id:
        raise ValueError("case mismatch")
    if bool(data["notice"]) != notice:
        raise ValueError("notice mismatch")
    if notice and (data["notice"]["notice_id"], data["notice"]["version"]) != ("MX-N01", "v1"):
        raise ValueError("unexpected notice")
    verified = compare(data["case"], data["baseline"], data["candidates"], data["case"]["event"])
    if (not verified["baseline"]["valid"] or not _matches(data["baseline_report"], verified["baseline"])
            or not _matches(verified, data["evaluation"])):
        raise ValueError("schedule did not pass validation")
    options = verified["nondominated"]
    if data["status"] != ("awaiting_choice" if options else "blocked"):
        raise ValueError("unexpected status")
    if options and data["recommendation"]["strategy"] not in options:
        raise ValueError("unexpected recommendation")
    _json(data)  # Validate serializability before publishing a completed run.
    return data


def _default_session():
    from ist.live import LiveSession
    return LiveSession()


def _default_ready():
    from ist import live
    return hasattr(live, "LiveSession") and getattr(live, "readiness", lambda: True)()


def _close_pair(session):
    try:
        close = getattr(session, "close_pair", None)
        if close:
            close()
    except Exception:
        # Closed or expired remotely. Cleanup must not log a transport error or alter B1.
        pass


class Runs:
    """One lock protects state transitions only. All remote I/O is outside it."""

    def __init__(self, factory, readiness):
        self.factory = factory or _default_session
        self.readiness = readiness or (_default_ready if factory is None else lambda: True)
        self.lock = Lock()
        self.records = {}
        self.sessions = {}
        self.timers = {}

    def _expire(self):
        # Recheck on access as well as by timer, including after the host resumes from sleep.
        expired = []
        with self.lock:
            now = monotonic()
            for uid in list(self.timers):
                if self.sessions[uid].pair_deadline <= now:
                    self.timers.pop(uid).cancel()
                    expired.append(self.sessions.pop(uid))
                    self.records[uid].update(status="failed", error=ERRORS["expired"])
        for session in expired:
            _close_pair(session)

    def ready(self):
        try:
            return self.readiness() is True
        except Exception:
            return False

    def _get(self, uid):
        if uid not in self.records:
            raise RequestError(404, "找不到这次运行，请重新开始。")
        return self.records[uid]

    def snapshot(self, uid):
        self._expire()
        with self.lock:
            return deepcopy(self._get(uid))

    def _emit(self, record, message):
        if not isinstance(message, str) or not message.strip() or _PRIVATE.search(message):
            return
        message = " ".join(message.split())[:300]
        at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.lock:
            if record["status"] in ("running", "selecting"):
                record["events"].append({"message": message, "at": at})
                del record["events"][:-100]

    def _launch(self, record, task, *args):
        def worker():
            try:
                task(record, *args)
            except Exception as exc:
                # The request may already have reached IST. Never retry a choice
                # automatically or report success without a matching receipt.
                with self.lock:
                    self.sessions.pop(record["run_id"], None)
                    code = getattr(exc, "code", None)
                    message = ERRORS.get(code) if isinstance(code, str) else None
                    if getattr(exc, "step", None) == "tools" and isinstance(code, str):
                        message = TOOL_ERRORS.get(code, message)
                        if message and record["status"] == "selecting":
                            message = "尚未向 IST 提交选择。" + message
                    record["error"] = message or "未能完成 IST 调用或结果校验，请复核后重新运行。"
                    if record["status"] == "selecting":
                        record["error"] = "本机未生成 B1。" + record["error"]
                    record["status"] = "failed"

        response = {"run_id": record["run_id"], "status": record["status"]}
        Thread(target=worker, daemon=True).start()
        return response

    def start(self, body):
        if (set(body) != {"case_id", "notice", "instruction"}
                or body["case_id"] not in ("teacher", "conflict")
                or type(body["notice"]) is not bool
                or not isinstance(body["instruction"], str)
                or len(body["instruction"]) > 800 or "\x00" in body["instruction"]):
            raise RequestError(400, "请指定受支持的案例、是否启用通知及 800 字以内的指令。")
        if not self.ready():
            raise RequestError(503, UNAVAILABLE)
        self._expire()
        uid = secrets.token_hex(16)
        record = dict(run_id=uid, case_id=body["case_id"], notice=body["notice"],
                      status="running", events=[], result=None, choice=None, selection=None, error=None)
        with self.lock:
            if len(self.records) >= MAX_RUNS:
                oldest = next((k for k, r in self.records.items()
                               if r["status"] in ("failed", "selected", "blocked")), None)
                if oldest is None:
                    raise RequestError(429, "有过多尚未完成的会话，请先完成已有任务。")
                del self.records[oldest]
            self.records[uid] = record
            return self._launch(record, self._run, body["instruction"])

    def _run(self, record, instruction):
        session = self.factory()
        retained = False
        try:
            if self.factory is _default_session:
                from ist.live import mode_info
                with self.lock:
                    record.update(mode_info(session.settings))
            uid, case_id, notice = record["run_id"], record["case_id"], record["notice"]
            data = session.run(case_id, notice, instruction, lambda msg: self._emit(record, msg))
            public = _verified_result(data, case_id, notice)
            with self.lock:
                if public["status"] == "awaiting_choice":
                    deadline = getattr(session, "pair_deadline", None)
                    if deadline is not None:
                        timer = Timer(max(0, deadline - monotonic()), self._expire)
                        timer.daemon = True
                        timer.start()
                        self.timers[uid] = timer
                    self.sessions[uid] = session
                    retained = True
                record.update(status=public["status"], result=public)
        finally:
            if not retained:
                _close_pair(session)

    def select(self, uid, body):
        if set(body) != {"choice"} or body["choice"] not in ("urgent", "protect", "stable"):
            raise RequestError(400, "请提交一个有效的候选标识。")
        choice = body["choice"]
        self._expire()
        with self.lock:
            record = self._get(uid)
            if record["status"] != "awaiting_choice":
                raise RequestError(409, "当前阶段不能采纳，请刷新查看运行状态。")
            if choice not in record["result"]["evaluation"]["nondominated"]:
                raise RequestError(409, "只能采纳本轮通过校验、未被合并的候选。")
            if uid in self.timers:
                self.timers.pop(uid).cancel()
            record.update(status="selecting", choice=choice)
            return self._launch(record, self._select, self.sessions.pop(uid), choice)

    def _select(self, record, session, choice):
        try:
            expected = adopt(record["result"], choice)
            actual = session.select(choice, lambda msg: self._emit(record, msg))
            if not isinstance(actual, dict) or not _matches({k: actual.get(k) for k in expected}, expected):
                raise ValueError("selection mismatch")
            with self.lock:
                record.update(status="selected", selection=expected)
        finally:
            _close_pair(session)


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *args):
        # Even malformed request lines can contain secrets.
        pass

    def _reply(self, status, body, nonce=None):
        self.send_response(status)
        self.send_header("Content-Type", ("text/html" if nonce else "application/json") + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        policy = "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
        if nonce:
            policy += (f"; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
                       "img-src data:; connect-src 'self'")
        self.send_header("Content-Security-Policy", policy)
        self.end_headers()
        self.wfile.write(body)

    def _check(self, post):
        host = "127.0.0.1:" + str(self.server.server_port)
        hosts, origins = self.headers.get_all("Host"), self.headers.get_all("Origin")
        if hosts != [host] or ((post or origins) and origins != ["http://" + host]):
            raise RequestError(403, "请从本机工作台发起请求。")
        if self.headers.get("Sec-Fetch-Site", "none") not in ("none", "same-origin"):
            raise RequestError(403, "不接受跨站请求。")
        if post:
            tokens = self.headers.get_all("X-Machina-CSRF", [])
            if len(tokens) != 1 or not hmac.compare_digest(tokens[0].encode(), self.server.csrf.encode()):
                raise RequestError(403, "页面验证已失效，请刷新后重试。")

    def _body(self):
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "仅支持 JSON 请求。")
        lengths = self.headers.get_all("Content-Length", [])
        if ("Transfer-Encoding" in self.headers or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,9}", lengths[0])):
            raise RequestError(400, "请求长度无效。")
        size = int(lengths[0])
        if size > MAX_BODY:
            raise RequestError(413, "请求过长。")
        try:
            raw = self.rfile.read(size)
            value = json.loads(raw.decode(), object_pairs_hook=_unique_keys)
            if not isinstance(value, dict) or len(raw) != size:
                raise ValueError()
            _json(value)  # Reject non-finite numbers and invalid Unicode escapes.
            return value
        except (ValueError, RecursionError, TimeoutError):
            raise RequestError(400, "JSON 格式无效。") from None

    def _handle(self):
        post = self.command == "POST"
        try:
            self._check(post)
            runs = self.server.runs
            if self.path in ("/", "/index.html") and not post:
                page = INDEX.read_text(encoding="utf-8")
                nonce = secrets.token_urlsafe(18)
                meta = f'<meta name="machina-csrf" content="{self.server.csrf}">'
                page = page.replace("</head>", meta + "</head>", 1)
                page = page.replace("<script>", f'<script nonce="{nonce}">')
                return self._reply(200, page.encode(), nonce)
            if self.path == "/api/health" and not post:
                ready = runs.ready()
                mode = {}
                if ready and runs.factory is _default_session:
                    from ist.live import mode_info
                    mode = mode_info()
                return self._reply(200, _json(dict(ready=ready, error=None if ready else UNAVAILABLE, **mode)))
            if self.path == "/api/runs" and post:
                return self._reply(202, _json(runs.start(self._body())))
            route = RUN_PATH.fullmatch(self.path)
            if route and post == bool(route[2]):
                if post:
                    return self._reply(202, _json(runs.select(route[1], self._body())))
                return self._reply(200, _json(runs.snapshot(route[1])))
            raise RequestError(404, "未找到此资源。")
        except RequestError as exc:
            self._reply(exc.status, _json({"error": str(exc)}))
        except (ConnectionError, TimeoutError):
            return
        except Exception:
            self.send_error(500)

    do_GET = _handle
    do_POST = _handle

    def send_error(self, code, message=None, explain=None):
        # BaseHTTPRequestHandler sometimes includes user input in its errors.
        self._reply(code, _json({"error": "请求无法处理。"}))


def create_server(port=8767, session_factory=None, *, readiness=None):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.csrf = secrets.token_urlsafe(32)
    server.runs = Runs(session_factory, readiness)
    return server


def main():
    parser = argparse.ArgumentParser(description="启动智铣本机工作台")
    parser.add_argument("--port", type=int, default=8767)
    args = parser.parse_args()
    with create_server(args.port) as httpd:
        print(f"智铣本机工作台 http://127.0.0.1:{httpd.server_port}/", flush=True)
        if not httpd.runs.ready():
            print(UNAVAILABLE, flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
