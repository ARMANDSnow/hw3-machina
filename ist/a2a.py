"""Optional synchronous A2A v0.3 JSON-RPC transport, one instance per run.

The caller supplies a trusted card URL and verifies the returned business
receipt separately. No endpoint discovery, web credentials or send retries.
"""
import json
import re
import time
from typing import Callable
from uuid import uuid4

import httpx


class A2AError(RuntimeError):
    """Only expose a stable category. Server errors may contain private data."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _require(ok, code="proof"):
    if not ok:
        raise A2AError(code)


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _url(value, origin=None):
    _require(_nonempty(value) and not re.search(r"[\s\\?#@]", value), "config")
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, ValueError):
        raise A2AError("config") from None
    _require(url.scheme in ("http", "https") and url.raw_host and b"%" not in url.raw_host
             and not url.userinfo and (url.port is None or 0 < url.port < 65536), "config")
    if origin is not None:
        _require((url.scheme, url.raw_host, url.port) ==
                 (origin.scheme, origin.raw_host, origin.port), "config")
    return url


def _endpoint(card, origin):
    _require(card.get("protocolVersion") == "0.3.0" and all(
        _nonempty(card.get(key)) for key in ("name", "description", "version")), "config")
    _require(isinstance(card.get("skills"), list)
             and isinstance(card.get("capabilities"), dict), "config")
    security = card.get("security", [])
    extensions = card["capabilities"].get("extensions", [])
    _require(isinstance(security, list) and (not security or {} in security)
             and isinstance(extensions, list) and all(
                 isinstance(ext, dict) and not ext.get("required") for ext in extensions), "config")
    for key in ("defaultInputModes", "defaultOutputModes"):
        modes = card.get(key)
        _require(isinstance(modes, list) and any(
            mode in modes for mode in ("text/plain", "text", "text/*", "*/*")), "config")
    primary = _url(card.get("url"), origin)
    transport = card.get("preferredTransport", "JSONRPC")
    if transport == "JSONRPC":
        return primary
    interfaces = card.get("additionalInterfaces")
    _require(transport in ("HTTP+JSON", "GRPC") and isinstance(interfaces, list), "config")
    for interface in interfaces:
        if isinstance(interface, dict) and interface.get("transport") == "JSONRPC":
            return _url(interface.get("url"), origin)
    raise A2AError("config")


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate fields")
    return obj


def _request(client, url, rpc=None, timeout=10):
    code = "config" if rpc is None else "proof"
    method = "GET" if rpc is None else "POST"
    deadline = time.monotonic() + timeout
    limits = httpx.Timeout(timeout, connect=min(8, timeout))
    try:
        with client.stream(method, url, json=rpc, timeout=limits) as r:
            if r.is_redirect or r.status_code in (401, 403, 404, 405):
                raise A2AError("config")
            if r.status_code in (408, 504):
                raise A2AError("timeout")
            _require(r.status_code == 200, "network" if r.status_code >= 500 else "agent")
            body = bytearray()
            for chunk in r.iter_bytes():
                _require(time.monotonic() <= deadline, "timeout")
                body.extend(chunk)
                _require(len(body) <= 2_000_000, code)
        data = json.loads(body, object_pairs_hook=_unique)
    except httpx.TimeoutException:
        raise A2AError("timeout") from None
    except httpx.HTTPError:
        raise A2AError("network") from None
    except (ValueError, RecursionError):
        raise A2AError(code) from None
    _require(isinstance(data, dict), code)
    if rpc is None:
        return data
    _require(data.get("jsonrpc") == "2.0" and data.get("id") == rpc["id"]
             and ("result" in data) != ("error" in data))
    if "error" in data:
        raise A2AError("agent")
    _require(isinstance(data["result"], dict))
    return data["result"]


def _text(obj):
    parts = obj.get("parts")
    _require(isinstance(parts, list) and parts and all(
        isinstance(p, dict) and p.get("kind") == "text" and _nonempty(p.get("text"))
        for p in parts))
    return "\n".join(p["text"] for p in parts)


def _agent_message(obj, context, task):
    _require(isinstance(obj, dict) and obj.get("kind") == "message"
             and obj.get("role") == "agent" and _nonempty(obj.get("messageId"))
             and obj.get("contextId", context) == context and obj.get("taskId", task) == task)
    return _text(obj)


class A2A:
    """Send one user message per ask. Only an interrupted task may be resumed."""

    def __init__(self, card_url: str):
        self._card = _url(card_url)
        self._rpc_url = None
        self.context_id = self._pending = None
        self._completed = set()
        self._messages = set()

    def ask(self, message: str, emit: Callable[[str], None]) -> str:
        _require(_nonempty(message), "config")
        with httpx.Client(trust_env=False, follow_redirects=False) as client:
            if self._rpc_url is None:
                emit("正在核验 A2A 智能体卡片")
                self._rpc_url = _endpoint(_request(client, self._card), self._card)
            emit("正在向 IST 智能体发送消息")
            return self._exchange(client, message, emit)

    def _exchange(self, client, message, emit):
        context, task = self.context_id, self._pending
        msg = {"kind": "message", "role": "user", "messageId": uuid4().hex,
               "parts": [{"kind": "text", "text": message}]}
        if context:
            msg["contextId"] = context
        if task:
            msg["taskId"] = task
        method = "message/send"
        config = {"blocking": True, "acceptedOutputModes": ["text/plain"], "historyLength": 0}
        params = {"message": msg, "configuration": config}
        deadline = time.monotonic() + 120
        for attempt in range(61):
            remaining = deadline - time.monotonic()
            _require(remaining > 0, "timeout")
            rpc = {"jsonrpc": "2.0", "method": method, "id": uuid4().hex, "params": params}
            result = _request(client, self._rpc_url, rpc, remaining)
            # A follow-up must never silently start a new conversation.
            _require(_nonempty(result.get("contextId"))
                     and (not context or result["contextId"] == context))
            context = result["contextId"]
            if result.get("kind") == "message":
                _require(method == "message/send" and result.get("taskId") == task)
                return self._finish(context, task, msg["messageId"], result)

            _require(result.get("kind") == "task" and isinstance(result.get("status"), dict)
                     and _nonempty(result.get("id")) and (not task or result["id"] == task)
                     and result["id"] not in self._completed)
            task = result["id"]
            status = result["status"]
            state = status.get("state")
            if state in ("submitted", "working"):
                if not attempt:
                    emit("IST 任务正在运行，等待处理结果")
                method, params = "tasks/get", {"id": task, "historyLength": 0}
                time.sleep(max(0, min(1, deadline - time.monotonic())))
                continue
            if state == "auth-required":
                raise A2AError("config")
            if state in ("failed", "canceled", "rejected", "unknown"):
                raise A2AError("agent")
            _require(state in ("completed", "input-required"))
            return self._finish(context, task, msg["messageId"], status.get("message"),
                                result.get("artifacts"), pending=state == "input-required")
        raise A2AError("timeout")

    def _finish(self, context, task, sent_id, reply, artifacts=None, *, pending=False):
        """Read the current answer only. Task history can contain old receipts."""
        answer = None
        if reply is not None:
            answer = _agent_message(reply, context, task)
            _require(reply["messageId"] != sent_id and reply["messageId"] not in self._messages)
        if artifacts and (not pending or answer is None):
            _require(isinstance(artifacts, list) and len(artifacts) == 1
                     and isinstance(artifacts[0], dict) and _nonempty(artifacts[0].get("artifactId")))
            answer = _text(artifacts[0])
        _require(answer is not None)
        if reply is not None:
            self._messages.add(reply["messageId"])
        self.context_id = context
        self._pending = task if pending else None
        if task and not pending:
            self._completed.add(task)
        return answer
