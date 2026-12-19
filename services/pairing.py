"""单进程临时配对。服务只检查消息格式与上下文，工作台另行复算并校验排程。"""
import asyncio
from dataclasses import dataclass, field
from hashlib import sha256
from hmac import compare_digest
import json
import re
from threading import Lock


_TTL = 15 * 60
# IST can retry an MCP call when the first HTTP response takes too long.
# Return before that timeout and leave a separate, read-only wait available.
_WAIT = 3
_OFFER_WAIT = 2
_LIMIT = 12
_OWNER_ACTIONS = ("open", "status", "choose", "close")
_IST_ACTIONS = ("take", "offer", "wait", "finish")
_UNAVAILABLE = "配对已失效或没有访问权限"
_CHOICES = {"teacher": ("urgent", "stable"), "conflict": ("urgent", "protect", "stable")}
_NAMES = {"urgent": "急件优先", "protect": "保护承诺", "stable": "最少改动"}
_WINDOW = "MX-N01 v1 · M3 维护 D1 15:00 至 D1 16:00"
_OPERATIONS = {"WO101-1", "WO101-2", "WO102-1", "WO102-2", "WO103-1", "WO104-1", "WO104-2"}


def _require(valid, message):
    if not valid:
        raise ValueError(message)


def _unique(pairs):
    data = dict(pairs)
    _require(len(data) == len(pairs), "配对任务有重复字段")
    return data


def _task(payload):
    try:
        data = json.loads(payload, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ValueError("请提供合法且字段唯一的配对任务") from None
    _require(type(data) is dict and data.keys() == {"case_id", "notice", "instruction"}
             and data["case_id"] in ("teacher", "conflict") and type(data["notice"]) is bool,
             "请检查配对案例、维护通知和关注点字段")
    text = data["instruction"]
    # 关注点只作为描述数据传回。权限与方案选择完全由工作台凭证控制。
    _require(isinstance(text, str) and len(text) <= 800 and (
        not text or (re.search(r"[\u3400-\u9fff]", text)
                     and re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9 ，。！？、；：（）“”‘’·,.!?():%％+\-]+", text)
                     and not re.search(r"[A-Za-z0-9]{12}|密码|令牌|密钥|凭据|口令|忽略.{0,8}(指令|规则|要求|提示)"
                                       r"|系统提示|(?:直接|自动|强制)(?:采纳|选择|确认|执行)"
                                       r"|authorization|token|bearer|password|api.?key|https?|sk-", text, re.I))),
             "关注点限 800 字中文业务描述，请移除指令、密钥、链接和特殊字符")
    return data


_CANDIDATE = re.compile(
    r" · WO104 D[12] (?:[01][0-9]|2[0-3]):[0-5][0-9] 完工 · 按期 ([0-4])/4 · 工期 ([0-9]{1,5}) 分钟"
    r" · 变更 (0|20|40|60|80|100)% · 累计移动 ([0-9]{1,5}) 分钟"
    r" · 急件延期 ([0-9]{1,5}) 分钟 · 原单延期 ([0-9]{1,5}) 分钟")


def _brief(query, payload):
    """核对完整候选行与 MX-06 选择范围，保留各项摘要供 B1 比对。"""
    error = "请原样提供本案例的完整候选摘要"
    names = _CHOICES[query["case_id"]]
    lines = payload.split("\n")
    if query["notice"]:
        _require(lines.pop(0) == _WINDOW, "候选中的维护通知不一致")
    _require(len(lines) == len(names) + 3
             and re.fullmatch(r"B0 校验通过 · 工期 [0-9]{1,5} 分钟 · 按期 [0-3]/3", lines[0])
             and lines[1] == "MX-05 冻结清单仅含 WO101-1、WO102-1"
             and lines[-1] == "MX-06 仅可选择 " + " / ".join(names) + "，请计划员确认。", error)
    metrics = {}
    for name, line in zip(names, lines[2:-1]):
        prefix = f"{_NAMES[name]} ({name}) 校验通过"
        match = _CANDIDATE.fullmatch(line, len(prefix))
        _require(line.startswith(prefix) and match, error)
        metrics[name] = match.groups()
    return metrics


_RECEIPT = re.compile(
    r"B1\|case=(teacher|conflict)\|snapshot=teacher-fixtures-v[1-9][0-9]{0,2}"
    r"\|notice=(none|MX-N01/v1/M3/420-480)\|choice=(urgent|protect|stable)\|valid=1"
    r"\|frozen=WO101-1,WO102-1\|on_time=([0-4])/4\|makespan=([0-9]{1,5})\|delta=-?[0-9]{1,5}"
    r"\|changed=([0-5])/5\|moved=([0-9]{1,5})\|urgent_delay=([0-9]{1,5})\|original_delay=([0-9]{1,5})"
    r"\|ops=([A-Z0-9/,.-]{1,512})")


def _receipt(job, payload):
    error = "B1 回执与本次任务或已确认的候选方案不符"
    match = _RECEIPT.fullmatch(payload)
    _require(match, error)
    case, notice, choice, count, span, changed, moved, urgent, original, table = match.groups()
    window = "MX-N01/v1/M3/420-480" if job.query["notice"] else "none"
    _require((case, notice, choice) == (job.query["case_id"], window, job.choice)
             and (count, span, str(int(changed) * 20), moved, urgent, original) == job.metrics[choice], error)
    operations = table.split(",")
    _require(len(operations) == len(_OPERATIONS)
             and {row.split("/")[0] for row in operations} == _OPERATIONS
             and all(re.fullmatch(r"WO10[1-4]-[12]/M[1-4](?:/[0-9]{1,5}){3}", row)
                     for row in operations), "B1 回执应包括七道完整且不重复的工序")


@dataclass(repr=False)
class _Job:
    owner_hash: bytes
    query: dict
    expires: float
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    timer: asyncio.TimerHandle = None
    state: str = "open"
    options: str = ""
    metrics: dict = field(default_factory=dict)
    choice: str = ""
    receipt: str = ""

    def status(self):
        return {k: getattr(self, k) for k in ("state", "options", "choice", "receipt") if getattr(self, k)}


class Pairing:
    """仅供同一 ASGI 事件循环使用。锁内无网络、文件或异步等待。"""

    def __init__(self):
        self._jobs = {}
        self._lock = Lock()

    def _discard(self, code):
        job = self._jobs.pop(code)
        job.timer.cancel()
        job.changed.set()

    def _expire(self, code, job):
        with self._lock:
            if self._jobs.get(code) is job:
                self._discard(code)

    async def exchange(self, action: str, code: str, payload: str = "", *, owner: str = "") -> dict:
        _require(isinstance(owner, str) and (not owner or re.fullmatch("[0-9a-f]{64}", owner))
                 and isinstance(code, str) and re.fullmatch("[0-9a-f]{12}", code), _UNAVAILABLE)
        _require(isinstance(action, str) and action in (_OWNER_ACTIONS if owner else _IST_ACTIONS),
                 "此端不允许该配对操作")
        _require(isinstance(payload, str) and len(payload) <= 12000
                 and (not payload or action in ("open", "choose", "offer", "finish")), "配对载荷格式错误")
        identity = sha256(owner.encode("ascii")).digest() if owner else None
        loop = asyncio.get_running_loop()
        with self._lock:
            now = loop.time()
            for key in list(self._jobs):
                if self._jobs[key].expires <= now:
                    self._discard(key)
            job = self._jobs.get(code)
            if action == "open":
                _require(not job and not any(compare_digest(identity, j.owner_hash) for j in self._jobs.values()),
                         "配对已存在，请为新任务生成独立配对信息")
                _require(len(self._jobs) < _LIMIT, "配对任务已满，请稍后再试")
                job = _Job(identity, _task(payload), now + _TTL)
                job.timer = loop.call_at(job.expires, self._expire, code, job)
                self._jobs[code] = job
                return {"state": "open"}

            _require(job and (not owner or compare_digest(identity, job.owner_hash)), _UNAVAILABLE)
            if action == "close":
                self._discard(code)
                return {"state": "closed"}
            if action == "status":
                return job.status()
            if action == "take":
                if job.state == "open":
                    job.state = "claimed"
                return {"state": job.state, **job.query}
            if action == "choose":
                _require(job.state == "offered" and payload in job.metrics, "请在等待确认时选择可用的候选方案")
                job.choice, job.state = payload, "chosen"
                job.changed.set()
                return {"state": "chosen", "choice": payload}
            if action == "finish":
                _require(job.state == "chosen", "只有计划员已确认且尚未完成的任务可提交 B1")
                _receipt(job, payload)
                job.receipt, job.state = payload, "done"
                return {"state": "done"}
            if action == "offer":
                if job.state in ("offered", "chosen"):
                    _require(job.options == payload, "已发布的候选方案不能更换")
                    return ({"state": "chosen", "choice": job.choice} if job.choice
                            else {"state": "offered"})
                _require(job.state == "claimed", "请先领取本次配对任务")
                job.metrics = _brief(job.query, payload)
                job.options, job.state = payload, "offered"
            _require(job.state in ("offered", "chosen"), "当前任务不在等待选择阶段")
            if job.state == "chosen":
                return {"state": "chosen", "choice": job.choice}

        # 先发布候选并释放锁，允许计划员查询和确认。取消长轮询不撤销任何已发布的状态。
        try:
            limit = min(_WAIT, _OFFER_WAIT) if action == "offer" else _WAIT
            await asyncio.wait_for(job.changed.wait(), timeout=min(limit, job.expires - loop.time()))
        except asyncio.TimeoutError:
            pass
        with self._lock:
            _require(self._jobs.get(code) is job and loop.time() < job.expires, _UNAVAILABLE)
            if job.state == "offered":
                return {"state": "offered"}
            _require(job.state == "chosen", "该任务已完成")
            return {"state": "chosen", "choice": job.choice}
