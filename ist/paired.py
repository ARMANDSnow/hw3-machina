"""One workbench-side pairing over the stateless, JSON-only Machina MCP.

Only the short code is public. The owner header never enters MCP arguments,
prompts or progress events. LiveSession must independently verify both texts.
"""
import json
import re
import secrets
import time
from typing import Callable

import httpx

from ist.gateway import LiveError, require


PROTOCOL = "2025-11-25"
TOOL = "exchange_schedule"
ROUND_SECONDS = 360
POLL_SECONDS = 2
# Match services.pairing's absolute TTL. Include the planner's decision time.
PAIR_SECONDS = 15 * 60
PRIVATE = re.compile(r"(?i)https?://|authorization|bearer\s|x-machina-owner|\bsk-[\w-]{8,}|"
                     r"(?:api[_-]?key|token|password|密码|令牌|密钥)\s*[:=：]")


def _endpoint(value):
    require(isinstance(value, str) and not re.search(r"[\s\\@?#]", value), "config", "tools")
    try:
        url = httpx.URL(value.rstrip("/") + "/mcp")
    except (ValueError, httpx.InvalidURL):
        raise LiveError("config", "tools") from None
    local = url.scheme == "http" and url.host in ("127.0.0.1", "localhost")
    require((local or url.scheme == "https") and url.raw_host and b"%" not in url.raw_host
            and not url.userinfo and (url.port is None or 0 < url.port < 65536), "config", "tools")
    return url


def _unique(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs), step="pair_duplicate")
    return data


def _object(text):
    try:
        value = json.loads(text, object_pairs_hook=_unique)
    except (ValueError, TypeError, RecursionError):
        raise LiveError("proof", "pair_format") from None
    require(isinstance(value, dict), step="pair_format")
    return value


class Paired:
    def __init__(self, tools_url: str, token: str):
        self._url = _endpoint(tools_url)
        require(isinstance(token, str) and re.fullmatch(r"[!-~]+", token), "config", "tools")
        self._token = token
        self._code = secrets.token_hex(6)
        self._client = None
        self._state = "new"
        self._sequence = 0
        self._opened = False
        self._options = None
        self.expires_at = None

    def _rpc(self, method, params, *, notify=False):
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            self._sequence += 1
            body["id"] = self._sequence
        remaining = self._deadline - time.monotonic()
        require(remaining > 0, "timeout", "pair")
        require(self._client is not None, "invalid", "pair")
        try:
            with self._client.stream("POST", self._url, json=body, timeout=min(10, remaining)) as r:
                if r.status_code in (408, 504):
                    raise LiveError("timeout", "pair")
                if r.is_redirect or r.status_code in (401, 403, 404, 405):
                    raise LiveError("config", "pair")
                require(r.is_success, "network" if r.status_code >= 500 else "agent", "pair")
                if notify:
                    return
                raw = bytearray()
                for chunk in r.iter_bytes():
                    require(time.monotonic() <= self._deadline, "timeout", "pair")
                    raw.extend(chunk)
                    require(len(raw) <= 1_000_000, step="pair_size")
        except httpx.TimeoutException:
            raise LiveError("timeout", "pair") from None
        except (httpx.HTTPError, OSError):
            raise LiveError("network", "pair") from None
        reply = _object(raw)
        require(reply.get("jsonrpc") == "2.0" and type(reply.get("id")) is int
                and reply["id"] == body["id"] and ("result" in reply) != ("error" in reply),
                step="pair_rpc")
        require("error" not in reply, "agent", "pair_rpc")
        require(isinstance(reply["result"], dict), step="pair_result")
        return reply["result"]

    def _connect(self):
        # Match the inventory client's network route for the same TLS origin.
        self._client = httpx.Client(trust_env=self._url.scheme == "https", follow_redirects=False, headers={
            "Accept": "application/json, text/event-stream",
            "Authorization": "Bearer " + self._token,
            "X-Machina-Owner": secrets.token_hex(32),
        })
        init = self._rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                         "clientInfo": {"name": "machina-workbench", "version": "1.0"}})
        version = init.get("protocolVersion")
        require(version in (PROTOCOL, "2025-06-18", "2025-03-26"), "config", "pair_protocol")
        self._client.headers["MCP-Protocol-Version"] = version
        self._rpc("notifications/initialized", {}, notify=True)
        tools = self._rpc("tools/list", {}).get("tools")
        require(isinstance(tools, list) and any(isinstance(t, dict) and t.get("name") == TOOL
                                               for t in tools), "config", "pair_tool")

    def _exchange(self, action, payload=""):
        args = {"action": action, "code": self._code, "payload": payload}
        result = self._rpc("tools/call", {"name": TOOL, "arguments": args})
        require(result.get("isError", False) is False, "agent", "pair_tool")
        data = result.get("structuredContent")
        if data is None:
            content = result.get("content")
            require(isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
                    and content[0].get("type") == "text", step="pair_text")
            data = _object(content[0].get("text"))
        require(isinstance(data, dict) and data.get("code", self._code) == self._code,
                step="pair_result")
        return data

    def _prepare_connection(self, emit):
        # This only negotiates the stateless protocol and lists tools. There is
        # no open, offer or selection until this method returns successfully.
        for attempt in range(3):
            try:
                self._connect()
                if attempt:
                    emit("已恢复教学接口连接，尚未提交配对任务")
                return
            except LiveError as exc:
                if (attempt == 2 or exc.code not in ("network", "timeout")
                        or time.monotonic() + 2 >= self._deadline):
                    raise
                if self._client:
                    self._client.close()
                    self._client = None
                time.sleep(1 + attempt)

    def _wait(self, emit, choice="", *, uncertain=""):
        # A stalled partner cannot cause another open or choose. Only status is polled.
        errors = 0
        for _ in range(ROUND_SECONDS // POLL_SECONDS):
            remaining = self._deadline - time.monotonic()
            require(remaining > 0, "timeout", "pair")
            # A tunnel can take over a minute to re-register. Preserve the
            # original owner and expiry, and only retry a read on the same job.
            delay = min(12, POLL_SECONDS * (2 ** min(errors, 3)))
            time.sleep(min(delay, remaining))
            require(time.monotonic() < self.expires_at, "expired", "pair")
            try:
                data = self._exchange("status")
                if errors:
                    emit("已恢复教学接口连接，已读回同一配对的状态")
                errors = 0
            except LiveError as exc:
                if exc.code not in ("timeout", "network") or time.monotonic() >= self._deadline:
                    raise
                errors += 1
                if errors == 1:
                    emit("本次状态查询未收到响应，正在重查。不会重复发送选择")
                continue
            state = data.get("state")
            if choice:
                if uncertain:
                    # A failed response does not tell us whether the single POST took effect.
                    # Require the complete original offer as well as the user's exact choice.
                    require(data.get("options") == self._options, step="pair_choice")
                    if state == "offered":
                        require(not data.get("choice") and not data.get("receipt"), step="pair_phase")
                        raise LiveError(uncertain, "pair_unconfirmed")
                require(state in ("chosen", "done") and data.get("choice") == choice
                        and data.get("options", self._options) == self._options, step="pair_choice")
                if uncertain:
                    emit("只读查询已核实本轮选择。若智能体已暂停，请在同一 IST 对话中发送继续指令")
                    uncertain = ""
                if state == "chosen":
                    require(not data.get("receipt"), step="pair_phase")
                    continue
                text = data.get("receipt")
            else:
                require(state in ("open", "claimed", "offered")
                        and not data.get("choice") and not data.get("receipt")
                        and not (self._state == "claimed" and state == "open"), step="pair_phase")
                if state == "claimed" and self._state != "claimed":
                    emit("IST 已认领本次配对，等待智能体返回候选方案")
                if state != "offered":
                    self._state = state
                    continue
                text = data.get("options")
            require(isinstance(text, str) and text.strip(), step="pair_receipt")
            return text
        raise LiveError("timeout", "pair")

    def propose(self, case_id: str, notice: bool, instruction: str, emit: Callable[[str], None]) -> str:
        require(self._state == "new" and case_id in ("teacher", "conflict")
                and type(notice) is bool and isinstance(instruction, str) and len(instruction) <= 800
                and not re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", instruction) and not PRIVATE.search(instruction)
                and self._token not in instruction, "invalid", "pair_open")
        self._state = "opening"
        self._deadline = time.monotonic() + ROUND_SECONDS
        try:
            self._prepare_connection(emit)
            payload = json.dumps({"case_id": case_id, "notice": notice, "instruction": instruction},
                                 ensure_ascii=False, separators=(",", ":"))
            # Open can succeed remotely even if we never receive its response.
            self._opened = True
            self.expires_at = time.monotonic() + PAIR_SECONDS
            require(self._exchange("open", payload).get("state") == "open", step="pair_open")
            self._state = "open"
            emit("IST 配对码 " + self._code)
            emit("请在 IST 智铣智能体中新建对话，发送包含上方配对码的完整配对指令")
            self._options = self._wait(emit)
            self._state = "offered"
            return self._options
        except Exception:
            self.close()
            raise

    def select(self, choice: str, emit: Callable[[str], None]) -> str:
        require(self._state == "offered" and choice in ("urgent", "protect", "stable"),
                "invalid", "pair_choice")
        self._state = "choosing"
        now = time.monotonic()
        self._deadline = min(now + ROUND_SECONDS, self.expires_at)
        try:
            require(now < self.expires_at, "expired", "pair")
            try:
                reply = self._exchange("choose", choice)
            except LiveError as error:
                if error.code not in ("network", "timeout"):
                    raise
                emit("未收到选择回包，正在只读查询配对状态。不会重复发送选择")
                return self._wait(emit, choice, uncertain=error.code)
            require(reply.get("state") == "chosen" and reply.get("choice") == choice,
                    step="pair_choice")
            emit("已提交计划员选择。若智能体已暂停，请在同一 IST 对话中发送继续指令")
            return self._wait(emit, choice)
        finally:
            self.close()

    def close(self):
        """Single best-effort cleanup, also safe on an abandoned proposal."""
        if self._state == "closed":
            return
        self._state = "closed"
        self._token = self._options = None
        if self._client is not None:
            if self._opened and time.monotonic() < self.expires_at:
                self._deadline = time.monotonic() + 2
                try:
                    self._exchange("close")
                except LiveError:
                    pass
            try:
                self._client.close()
            except (httpx.HTTPError, OSError):
                pass
            finally:
                self._client = None
