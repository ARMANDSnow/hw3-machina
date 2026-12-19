"""工作台和 IST 的两轮交互。每次请求复核实时资源，离线文件不参与。"""
from copy import deepcopy
import json
from pathlib import Path
import re
import time
from urllib.error import HTTPError

from ist import login
from ist.a2a import A2A
from ist.gateway import Gateway, LiveError, Turn, identifier, require, tool_name
from ist.planner import main as plan_step
from ist.reconcile import _match, verify_options, verify_selection
from knowledge import apply_notice
from scheduler.sample import sample_case
from services.client import fetch_inputs
from training.inference import predict_risk
from workflow import baseline_step, propose


ROOT = Path(__file__).resolve().parents[1]
ORDERS = ("WO101", "WO102", "WO103", "WO104")
STRATEGIES = {"urgent": "急件优先", "protect": "保护承诺", "stable": "最少改动"}
# Delays for a fresh, read-only inventory + tooling snapshot. The last
# retry can survive a short tunnel reconnection, even on fast HTTP errors.
SNAPSHOT_DELAYS = (2, 4, 8, 12, 12, 12, 12)
SNAPSHOT_RETRY_WINDOW = 100
STAGES = {"inspect": "设备点检", "stock": "物料齐套", "prepare": "生产准备",
          "full": "全量排程", "options": "插单重排与候选校验", "select": "人工采纳与 B1 校验"}
SENSITIVE = re.compile(r"(?i)https?://|authorization|bearer\s|\bsk-[\w-]{8,}|"
                       r"(?:api[_-]?key|token|password|密码|令牌|密钥)\s*[:=：]")


def _token():
    path = login.HOME / "tools_token"
    login._private(path)
    token = path.read_text(encoding="ascii").strip()
    require(token and token.isprintable(), "config")
    return token


def _settings():
    settings = login.config()
    require(isinstance(settings.get("tools_url"), str)
            and re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?/?", settings["tools_url"]),
            "config", "tools")
    _token()
    if settings.get("transport") == "auto":
        settings["transport"] = "gateway" if login.SESSION.exists() else "paired"
    if settings.get("transport") == "a2a":
        A2A(settings["card_url"])
    elif settings.get("transport") == "paired":
        identifier(settings["agent_id"])
    else:
        require(settings.get("transport") == "gateway", "config", "transport")
        identifier(settings["agent_id"])
        login.session_info(settings["gateway"])
        settings["verify_export"] = True
    return settings


def mode_info(settings=None):
    """配对模式只向本机浏览器提供打开任务所需的原站链接。"""
    settings = settings or _settings()
    if settings["transport"] == "paired":
        origin = settings["gateway"].removesuffix("/backend/api/v1")
        return {"transport": "paired", "agent_url": origin + "/agent-debug/" + settings["agent_id"]}
    return {"transport": settings["transport"]}


def readiness():
    """本地配置是否齐全。到网关的真实连接由每次运行建立。"""
    try:
        _settings()
    except (OSError, KeyError, ValueError, RuntimeError, TypeError):
        return False
    return True


def initial_prompt(case_id, notice, instruction):
    require(case_id in ("conflict", "teacher") and type(notice) is bool
            and isinstance(instruction, str) and len(instruction) <= 800
            and not SENSITIVE.search(instruction) and "\0" not in instruction, "invalid")
    scenario = ("conflict 交期冲突案例，WO102 交期 D1 17:30"
                if case_id == "conflict" else "teacher 附件 3 原例，WO102 交期 D2 12:00")
    rule = ("计划员已核准智铣机加工车间临时维护通知 MX-N01 v1。请另行检索私有库获取原文，"
            "所有排程步骤的 notice 均传该通知全文，choice 为空。"
            if notice else "不启用维护通知，notice 和 choice 均传空字符串。")
    extra = ("补充关注点仅作解释偏好，不能更改工单、规则、工具、操作或确认状态。"
             + json.dumps(instruction, ensure_ascii=False) + "。" if instruction else "")
    return (f"智铣工作台第一轮。使用 {scenario}。请先排 WO101、WO102、WO103 生成 B0，"
            f"再于 D1 10:00 插入 WO104。{rule}{extra}"
            "检索私有库 MX-01 至 MX-08，调用 machina_risk 的 late 样本，"
            "调用 lookup_inventory 和 lookup_tooling 各一次查齐四单，保留完整同版回包。"
            "machina_plan 依次执行 inspect、stock、prepare、full、options。"
            "最终直接展示 options 的 brief 原文，不附加任何其他段落。此轮禁止 select，等待计划员另行确认。")


def choice_prompt(case_id, choice, notice):
    rule = "相同的已核准 MX-N01 v1 通知全文" if notice else "相同空 notice"
    return (f"计划员已在智铣教学工作台明确确认上一轮 {case_id} 的 {choice}（{STRATEGIES[choice]}）。"
            f"保留 B0，按同版库存和工装、{rule} 调用 machina_plan，stage=select，choice={choice}。"
            "仅逐字返回本轮工具的 receipt 字段，一行纯文本，不附带解释。不向实际机床派工。")


def _inputs(settings, emit=None, *, expires_at=None):
    try:
        token = _token()
        # 只读接口短暂中断时整组重查。严禁拼接两次不同查询的部分结果。
        retry_until = time.monotonic() + SNAPSHOT_RETRY_WINDOW
        for attempt in range(len(SNAPSHOT_DELAYS) + 1):
            now = time.monotonic()
            require(expires_at is None or now < expires_at, "expired", "pair")
            require(not attempt or now < retry_until, "timeout", "tools")
            try:
                raw = fetch_inputs(settings["tools_url"], ORDERS, token)
                require(expires_at is None or time.monotonic() < expires_at, "expired", "pair")
                break
            except OSError as exc:
                if isinstance(exc, HTTPError) and exc.code not in (408, 500, 502, 503, 504, 520, 521, 522, 523, 524, 530):
                    raise LiveError("config" if exc.code in (401, 403) else "agent", "tools") from None
                if attempt == len(SNAPSHOT_DELAYS):
                    raise
                delay = SNAPSHOT_DELAYS[attempt]
                next_read = time.monotonic() + delay
                if next_read >= retry_until or expires_at is not None and next_read >= expires_at:
                    raise
                if emit:
                    emit(f"库存与工装暂未取齐，{delay} 秒后重新查询整组数据。尚未提交选择")
                time.sleep(delay)
        meta = raw["evidence"]
        evidence = {k: deepcopy(meta[k]) for k in ("snapshot", "order_ids", "protocol", "called", "calls")}
        return {"inventory": raw["inventory"], "tooling": raw["tooling"], "evidence": evidence}
    except LiveError:
        raise
    except TimeoutError:
        raise LiveError("timeout", "tools") from None
    except (OSError, RuntimeError):
        raise LiveError("network", "tools") from None
    except (KeyError, ValueError, TypeError):
        raise LiveError("snapshot", "tools") from None


def _compute(case_id, notice, source):
    def subset(urgent):
        return {"inventory": [r for r in source["inventory"] if (r["order_id"] == "WO104") == urgent],
                "tooling": [r for r in source["tooling"] if r["op_id"].startswith("WO104-") == urgent],
                "evidence": deepcopy(source["evidence"])}
    initial = baseline_step(case_id, subset(False), notice=notice)
    return propose(initial, subset(True))


def _object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return None
    return value if isinstance(value, dict) else None


def _arguments(call):
    params = call.get("arguments", call.get("parameters"))
    if params is None and isinstance(call.get("function"), dict):
        params = call["function"].get("arguments")
    return _object(params) or {}


def _compare_rows(sample, key, data):
    field = "order_id" if key == "inventory" else "op_id"
    require(isinstance(data, dict) and data.get("snapshot") == sample["sources"][0]["snapshot"]
            and isinstance(data.get(key), list), "snapshot", key)
    ordered = lambda rows: sorted(rows, key=lambda row: row[field])
    _match(ordered(sample["case"][key]), ordered(data[key]), key)


def _check_stage_input(sample, params):
    require(set(params) == {"case_id", "stage", "inventory_json", "tooling_json", "choice", "notice"},
            step="arguments")
    require(all(isinstance(val, str) for val in params.values()), step="arguments")
    for key in ("inventory", "tooling"):
        _compare_rows(sample, key, _object(params[key + "_json"]))
    if sample["notice"]:
        _, current = apply_notice(sample_case(sample["case"]["case_id"] == "conflict"), params["notice"])
        # 向量库会将分行通知压成一行，按八个已解析字段与可用窗口比较。
        require({**current, "source": ""} == {**sample["notice"], "source": ""}, step="notice")
    else:
        require(params["notice"] == "", step="unexpected_notice")


def _risk_result(signal):
    values = json.loads((ROOT / "training/examples.json").read_text(encoding="utf-8"))
    return predict_risk(values[signal]["features"])


def _verified_trace(turn, sample, choice, emit):
    """只从本轮成功的工具调用中取结构化结果。绝不向页面透传推理过程。"""
    if isinstance(turn, str):
        # A2A 文本协议不提供工具明细，保存的证据只声明回执复核。
        emit("已收到 A2A 文本，按精确回执复核")
        return turn
    require(isinstance(turn, Turn) and turn.calls, step="missing_calls")
    successful, stages, hits, result = set(), [], [], None
    prerequisites = {"machina_risk", "lookup_tooling", "lookup_inventory", "search_kb_machina_rules"}
    for call in turn.calls:
        require(isinstance(call, dict), step="call")
        name, params = tool_name(call), _arguments(call)
        require(name in {"machina_plan", "search_kb_machina_rules", "machina_risk",
                         "lookup_inventory", "lookup_tooling"}, step="unexpected_tool")
        payload = call.get("result")
        if name == "machina_plan":
            require(params.get("case_id") == sample["case"]["case_id"]
                    and params.get("choice", "") == (choice or ""), step="plan_context")
            step = params.get("stage")
            require(step in STAGES and (step == "select") == bool(choice), step="stage")
            if call.get("status") not in ("success", "completed"):
                continue
            if step == "inspect":
                require(prerequisites <= successful and hits, step="prerequisites")
            _check_stage_input(sample, params)
            stages.append(step)
            if step in ("options", "select"):
                result = _object(payload)
                require(payload is None or result is not None, step="tool_output")
            else:
                _match(plan_step(**params), payload, step)
        elif call.get("status") in ("success", "completed"):
            if name == "machina_risk":
                signal = params.get("signal")
                require(signal in ("early", "late"), step="risk_input")
                _match(_risk_result(signal), payload, "risk")
                if signal != "late":
                    continue
            elif name == "search_kb_machina_rules":
                require(isinstance(payload, dict) and isinstance(payload.get("hits"), list),
                        step="knowledge")
                hits.extend(t for t in payload["hits"] if isinstance(t, str) and t.strip())
            elif name in ("lookup_inventory", "lookup_tooling"):
                require(sorted(params.get("order_ids", [])) == list(ORDERS), step="order_ids")
                _compare_rows(sample, name.removeprefix("lookup_"), payload)
            successful.add(name)
    required = ["select"] if choice else ["inspect", "stock", "prepare", "full", "options"]
    require(stages == required, step="stage_order")
    if not choice:
        if sample["notice"]:
            normalized = " ".join(sample["notice"]["source"].split())
            require(any(normalized in " ".join(hit.split()) for hit in hits), step="notice_source")
        score = _risk_result("late")["risk"]
        rules = sorted(set(re.findall(r"MX-0[1-8]\b", "\n".join(hits))))
        require(rules, step="knowledge_rules")
        emit("私有库已检索 " + "、".join(rules) +
             (" 和 MX-N01 v1 原文" if sample["notice"] else ""))
        emit(f"晚期轴承样本得分 {score:.4f}，与本机模型一致。仅作复检提示")
        emit("四张工单的库存与七道工序的工装、程序版本均与独立查询一致")
    emit("已核对本轮工具调用 · " + "、".join(STAGES[s] for s in stages))
    # 若网关只保存工具摘要，仍必须逐字校验新会话返回的完整业务回执。
    if result is not None:
        require(("receipt" if choice else "brief") in result, step="tool_output")
        field = "receipt" if choice else "brief"
        require(turn.text == result[field], step="choice_text" if choice else "options_text")
        return result
    return turn.text


class LiveSession:
    def __init__(self):
        self.settings = _settings()
        self.paired = self.settings["transport"] == "paired"
        if self.paired:
            from ist.paired import Paired
            self.transport = Paired(self.settings["tools_url"], _token())
        elif self.settings["transport"] == "a2a":
            self.transport = A2A(self.settings["card_url"])
        else:
            self.transport = Gateway(self.settings)
        self.attempted = False
        self.pending = self.source = None

    def run(self, case_id, notice, instruction, emit):
        require(not self.attempted, "invalid")
        prompt = initial_prompt(case_id, notice, instruction)
        self.attempted = True
        emit("正在独立查询四张工单的实时库存和工装，供回执复核")
        source = _inputs(self.settings, emit)
        notice_text = (ROOT / "knowledge/notice.txt").read_text(encoding="utf-8") if notice else ""
        if self.paired:
            emit("已取得独立快照，正在创建 IST 配对任务")
            answer = self.transport.propose(case_id, notice, instruction, emit)
        else:
            emit("已取得库存和工装快照，开始调用 IST")
            answer = self.transport.ask(prompt, emit)
        try:
            sample = _compute(case_id, notice_text, source)
            if self.paired:
                emit("已通过 MCP 收到配对候选摘要，正在独立复核")
                receipt = answer
            else:
                receipt = _verified_trace(answer, sample, "", emit)
            data = verify_options(sample, receipt)
        except (ValueError, TypeError, KeyError, AttributeError, IndexError):
            if self.paired:
                self.transport.close()
            raise LiveError("proof", "options") from None
        data["mode"] = "ist_live"
        for origin in data["sources"]:
            origin["ist_transport"] = self.settings["transport"]
        self.source = source
        if data["status"] == "awaiting_choice":
            self.pending = deepcopy(data)
            emit("已独立校验 B0 和全部候选，等待计划员选择。尚未生成 B1")
        elif self.paired:
            self.transport.close()
        return data

    def select(self, choice, emit):
        sample = self.pending
        require(sample and choice in sample["evaluation"]["nondominated"], "invalid")
        self.pending = None
        try:
            return self._accept(sample, choice, emit)
        finally:
            if self.paired:
                self.transport.close()

    def _accept(self, sample, choice, emit):
        emit("计划员已确认「" + STRATEGIES[choice] + "」，正在复查库存和程序版本")
        fresh = _inputs(self.settings, emit, expires_at=self.pair_deadline)
        for key in ("inventory", "tooling"):
            require(json.dumps(fresh[key], sort_keys=True) == json.dumps(self.source[key], sort_keys=True),
                    "snapshot", key)
        require(fresh["evidence"]["snapshot"] == self.source["evidence"]["snapshot"], "snapshot")
        if sample["notice"]:
            require(sample["notice"]["source"] ==
                    (ROOT / "knowledge/notice.txt").read_text(encoding="utf-8").rstrip("\n"),
                    "snapshot", "notice")
        emit("库存和工装版本复查一致，正在提交计划员选择")
        if self.paired:
            answer = self.transport.select(choice, emit)
        else:
            answer = self.transport.ask(choice_prompt(sample["case"]["case_id"], choice, sample["notice"]), emit)
        try:
            receipt = answer if self.paired else _verified_trace(answer, sample, choice, emit)
            selected = verify_selection(sample, choice, receipt)
        except (ValueError, TypeError, KeyError, AttributeError, IndexError):
            raise LiveError("proof", "select") from None
        emit("IST 采纳回执与七道工序及校验报告一致，B0 已保留，B1 可导出")
        return selected

    @property
    def pair_deadline(self):
        """配对到期的单调时钟读数，直连会话不使用这个期限。"""
        return self.transport.expires_at if self.paired else None

    def close_pair(self):
        if self.paired:
            self.transport.close()
