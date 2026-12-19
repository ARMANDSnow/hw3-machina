"""IST 配置式智能体会话。与已登录网页独立，每次排程只创建一个会话。"""
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from threading import Lock
import time
from uuid import uuid4

import httpx

from ist import login


class LiveError(RuntimeError):
    """不把错误响应、请求头或上游地址带到浏览器。"""
    def __init__(self, code, step=""):
        self.code = code
        self.step = step
        super().__init__(code, step)


def require(condition, code="proof", step=""):
    if not condition:
        raise LiveError(code, step)


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value),
            "config", "identifier")
    return value


_refresh_lock = Lock()


class Connection:
    """只与本机配置的 IST 网关互通，认证过期时仅重试只读请求。"""
    def __init__(self, settings):
        self.url = settings["gateway"]
        self.user = self._credentials()["user_id"]

    def _credentials(self):
        try:
            info = login.session_info(self.url)
        except (OSError, TypeError, ValueError, KeyError):
            raise LiveError("login") from None
        require(getattr(self, "user", info["user_id"]) == info["user_id"], "login")
        return info

    def _refresh(self, old):
        with _refresh_lock:
            info = self._credentials()
            if info["access_token"] != old["access_token"]:
                return
            require(info.get("refresh_token"), "login")
            status, update = self._send("/auth/refresh", {"refresh_token": info["refresh_token"]}, {})
            require(status == 200 and isinstance(update, dict) and update.get("access_token")
                    and str(update.get("user_id", self.user)) == self.user, "login")
            # 独立登录可在网络请求等待期间完成，避免以旧响应覆盖新会话。
            if self._credentials() != info:
                return
            try:
                login.save_session(self.url, {**info, **update})
            except (OSError, TypeError, KeyError, ValueError):
                raise LiveError("login") from None

    def _send(self, path, body, headers):
        require(path.startswith("/") and not path.startswith("//") and ".." not in path, "config")
        try:
            with httpx.Client(follow_redirects=False, trust_env=False, timeout=httpx.Timeout(25, connect=8)) as client:
                method = "GET" if body is None else "POST"
                with client.stream(method, self.url + path, headers=headers, json=body) as r:
                    status = r.status_code
                    if not r.is_success:
                        return status, None
                    raw = bytearray()
                    for part in r.iter_bytes():
                        raw.extend(part)
                        require(len(raw) <= 12_000_000, "agent", "response_size")
            return status, json.loads(raw)
        except httpx.TimeoutException:
            raise LiveError("timeout", "gateway") from None
        except httpx.HTTPError:
            raise LiveError("network", "gateway") from None
        except (ValueError, RecursionError):
            raise LiveError("agent", "format") from None

    def request(self, path, body=None):
        for attempt in range(2):
            info = self._credentials()
            headers = {"Authorization": "Bearer " + info["access_token"],
                       "X-User-Id": self.user, "Accept": "application/json"}
            status, data = self._send(path, body, headers)
            if status == 401 and body is None and not attempt:
                self._refresh(info)
                continue
            if status in (401, 403):
                raise LiveError("login", str(status))
            if status in (408, 504):
                raise LiveError("timeout", str(status))
            require(200 <= status < 300, "network" if status >= 500 else "agent", str(status))
            return data


@dataclass(repr=False)
class Turn:
    text: str
    calls: list


def _current(rows, message_ids, prompt, session_id):
    """只认本轮被平台接受的消息。忽略上一轮的答复，拒绝有其他输入穿插的会话。"""
    require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows), "agent", "timeline")
    require(all(isinstance(r.get("message_id"), str) for r in rows if r.get("role") == "user"),
            step="message")
    start = [i for i, row in enumerate(rows)
             if row.get("role") == "user" and row.get("message_id") in message_ids]
    if not start:
        return None
    require(len(start) == 1, step="duplicate")
    user = rows[start[0]]
    require(user.get("content") == prompt and user.get("session_id", session_id) == session_id,
            step="message")
    replies = rows[start[0]+1:]
    require(not any(r.get("role") == "user" for r in replies), step="interleaved")
    answer = [r for r in replies if r.get("role") == "assistant"]
    if not answer:
        return None
    require(len(answer) == 1, step="multiple_answers")
    row = answer[0]
    require(row.get("session_id", session_id) == session_id, step="session")
    if row.get("root_message_id"):
        require(isinstance(row["root_message_id"], str) and row["root_message_id"] in message_ids,
                step="root_message")
    if user.get("turn_id") and row.get("turn_id"):
        require(user["turn_id"] == row["turn_id"], step="turn")
    return row


def tool_name(call):
    if not isinstance(call, dict):
        return ""
    name = call.get("tool_name") or call.get("name") or call.get("function_name")
    if not name and isinstance(call.get("function"), dict):
        name = call["function"].get("name")
    if not isinstance(name, str):
        return ""
    mcp = re.fullmatch(r"mcp_machina_tooling(?:_tmp)?_(lookup_inventory|lookup_tooling)_[a-f0-9]{8}", name)
    return mcp[1] if mcp else name


def _progress(row, emit, seen):
    names = {
        "search_kb_machina_rules": "私有知识库 · 检索车间规则",
        "machina_risk": "智能模型 · 轴承振动复检提示",
        "lookup_inventory": "库存工具 · 查询独立仓储 HTTP API",
        "lookup_tooling": "MCP · 工装和程序版本核对",
        "machina_plan": "机理模型 · 生产准备、排程与复核",
    }
    calls = row.get("tool_calls") or []
    require(isinstance(calls, list), "agent", "calls")
    for i, call in enumerate(calls):
        name = tool_name(call)
        if name in names and call.get("status") in ("completed", "success") and i not in seen:
            seen.add(i)
            kind = names[name]
            if name == "machina_plan":
                args = call.get("arguments") or call.get("parameters")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = None
                stages = {"inspect": "设备点检", "stock": "物料齐套", "prepare": "生产准备",
                          "full": "全量排程", "options": "插单重排和校验", "select": "采纳确认"}
                if isinstance(args, dict) and isinstance(args.get("stage"), str) and args["stage"] in stages:
                    kind = "机理模型 · " + stages[args["stage"]]
            emit(f"IST 记录 {i+1} · {kind}完成")
    return calls


class Gateway:
    """REST 会话与时间线。按本轮消息 ID 匹配，绝不自动重发指令。"""
    def __init__(self, settings):
        self.api = Connection(settings)
        self.agent_id = identifier(settings["agent_id"])
        self.session_id = None
        self.history = []
        self._prior_digest = None
        self.full_records = settings.get("verify_export", False)
        self.name = "智铣工作台 · " + uuid4().hex[:10]

    def open_session(self):
        agent = self.api.request("/agents/config-agents/" + self.agent_id)
        require(isinstance(agent, dict) and agent.get("id", self.agent_id) == self.agent_id,
                "config", "agent")
        project = identifier(agent.get("project_id"))
        data = self.api.request("/agents/config-sessions", {
            "project_id": project, "agent_id": self.agent_id, "name": self.name})
        require(isinstance(data, dict) and data.get("agent_id", self.agent_id) == self.agent_id,
                "agent", "create_session")
        self.session_id = identifier(data.get("session_id"))

    def _read(self, suffix, deadline, emit):
        """短时网络异常只重查本会话，绝不重发建会话、排程或确认请求。"""
        path = "/agents/config-sessions/" + self.session_id + suffix
        for attempt in range(3):
            try:
                return self.api.request(path)
            except LiveError as exc:
                if (attempt == 2 or exc.code not in ("timeout", "network")
                        or time.monotonic() + 2 >= deadline):
                    raise
                emit("未收到 IST 会话记录，正在重新读取。不会重发业务指令")
                time.sleep(1 + attempt)

    def ask(self, prompt, emit):
        if self.session_id is None:
            self.open_session()
            emit("已在 IST 建立独立会话 · " + self.name)
        else:
            # 先做只读验证，如凭据已过期，可在发送计划员选择前刷新。
            session = self.api.request("/agents/config-sessions/" + self.session_id)
            require(isinstance(session, dict) and session.get("session_id") == self.session_id
                    and session.get("agent_id", self.agent_id) == self.agent_id, step="session")
            if self.full_records:
                rows = self._read("/messages/export", time.monotonic() + 30, emit)
                self._check_history(rows)
            emit("已核对原 IST 会话 · " + self.name)
        client_id = "machina-" + uuid4().hex
        admitted = self.api.request("/agents/config-agents/" + self.agent_id + "/chat/admit", {
            "input": prompt, "message_content": prompt, "session_id": self.session_id,
            "mode": "queue", "context": {}, "files": [], "client_message_id": client_id})
        require(isinstance(admitted, dict) and admitted.get("accepted") is True and admitted.get("item_id"),
                "agent", "admit")
        require(admitted.get("session_id", self.session_id) == self.session_id, step="admit_session")
        ids = {client_id, identifier(admitted.get("message_id") or client_id)}
        emit("IST 已接收本轮指令，正在等待工具执行")
        seen = set()
        deadline = time.monotonic() + 330
        while time.monotonic() < deadline:
            rows = self._read("/timeline", deadline, emit)
            row = _current(rows, ids, prompt, self.session_id)
            if row:
                calls = _progress(row, emit, seen)
                status = row.get("status")
                require(status not in ("error", "failed", "cancelled", "interrupted")
                        and not row.get("error"), "agent", "response")
                if status in ("completed", "success", "final"):
                    text = row.get("content")
                    require(isinstance(text, str) and text.strip(), "agent", "no_answer")
                    if self.full_records:
                        from ist.transcript import transcript_turn
                        raw = self._read("/messages/export", deadline, emit)
                        self._check_history(raw, ids)
                        observed = transcript_turn(raw, ids, prompt)
                        require(observed.text == text.strip(), step="answer_match")
                        self.history.append(ids)
                        self._prior_digest = self._digest(raw)
                        emit("本轮会话记录与 IST 最终回复一致，正在对照原始工具回包")
                        return observed
                    return Turn(text.strip(), calls)
            time.sleep(1.65)
        raise LiveError("timeout", "timeline")

    def _check_history(self, rows, current=None):
        expected = self.history + ([current] if current else [])
        require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows), step="export")
        users = [r.get("message_id") for r in rows if r.get("role") == "user"]
        require(len(users) == len(expected) and all(
            isinstance(value, str) and value in ids for value, ids in zip(users, expected)
        ), step="interleaved")
        if self._prior_digest is not None:
            # 校验提交选择前和收到 B1 后的完整历史前缀，不接受同 ID 下替换的工单和回执。
            end = (next(i for i, row in enumerate(rows)
                        if row.get("role") == "user" and row.get("message_id") in current)
                   if current else len(rows))
            require(self._digest(rows[:end]) == self._prior_digest, step="prior_turn")

    @staticmethod
    def _digest(rows):
        # 仅保留已核验业务记录的摘要。排除平台计时、界面状态和助手中间草稿。
        stable = []
        for row in rows:
            fields = {key: row.get(key) for key in
                      ("role", "message_id", "turn_id", "status", "name", "tool_calls")}
            if row.get("role") != "assistant" or not row.get("tool_calls"):
                fields["content"] = row.get("content")
            if row.get("role") == "tool":
                metadata = row.get("metadata")
                require(isinstance(metadata, dict), step="tool_link")
                fields["tool_call_id"] = metadata.get("tool_call_id")
            stable.append(fields)
        return sha256(json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()).digest()
