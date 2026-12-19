"""复核当前 IST 调用的排程结果。会话、请求来源和采纳权限由调用方绑定。

精确文本回执只能核对其中的字段，不能证明工具执行。完整工序和指标始终由
本机用同批库存、工装与已批准的通知重算，不把模型生成的数值写入工作台。
"""

from copy import deepcopy
import json

from ist.planner import _brief, _summary, _table
from ist.receipt import selection_receipt
from workflow import adopt, baseline_step, propose


def _match(expected, value, field):
    """避免 Python 把布尔值视作整数，允许 JSON 传输时将 0.0 写为 0。"""
    if type(value) is type(expected):
        if isinstance(expected, dict) and expected.keys() == value.keys():
            for key, child in expected.items():
                _match(child, value[key], f"{field}.{key}")
            return
        if isinstance(expected, list) and len(expected) == len(value):
            for i, child in enumerate(expected):
                _match(child, value[i], f"{field}[{i}]")
            return
        if not isinstance(expected, (dict, list)) and value == expected:
            return
    elif type(expected) is float and type(value) is int and value == expected:
        return
    raise ValueError(f"{field} 与本轮复算结果不一致")


def _unique(items):
    data = dict(items)
    if len(data) != len(items):
        raise ValueError("IST 回执含重复字段")
    return data


def _check_response(received, expected, text, stage):
    if type(received) is str:
        if received == text:
            return
        try:
            received = json.loads(received, object_pairs_hook=_unique)
        except (json.JSONDecodeError, RecursionError):
            raise ValueError(f"IST {stage} 未返回完整对象或精确回执") from None
    if type(received) is not dict:
        raise ValueError(f"IST {stage} 回执格式错误")
    if stage == "select" and "receipt" in received:
        expected["receipt"] = text
    _match(expected, received, stage)


def _replay(result):
    """从原始行重建 B0、所有插单候选和独立校验，检查展示内容没有陈旧字段。"""
    try:
        case, notice = result["case"], result["notice"]
        if case["case_id"] not in ("teacher", "conflict"):
            raise ValueError("不支持的在线案例")
        original, urgent = result["sources"]
        snapshot = original["snapshot"]
        if (not isinstance(snapshot, str) or not snapshot.strip() or any(c in snapshot for c in "|\r\n")
                or snapshot != urgent["snapshot"]):
            raise ValueError("资源快照缺失或不一致")
        order_ids = [row["order_id"] for row in case["inventory"]]
        op_ids = [row["op_id"] for row in case["tooling"]]
        orders = case["orders"] + [case["event"]["order"]]
        if (sorted(order_ids) != sorted(o["order_id"] for o in orders)
                or sorted(op_ids) != sorted(op["op_id"] for o in orders for op in o["operations"])):
            raise ValueError("工单库存或工序准备记录不完整")

        def batch(is_urgent, source):
            ids = [oid for oid in order_ids if (oid == "WO104") == is_urgent]
            if ("order_ids" in source
                    and sorted(source["order_ids"]) not in (sorted(ids), sorted(order_ids))):
                raise ValueError("库存和工装查询的工单号与当前任务不匹配")
            return {
                "inventory": [i for i in case["inventory"] if (i["order_id"] == "WO104") == is_urgent],
                "tooling": [t for t in case["tooling"] if t["op_id"].startswith("WO104-") == is_urgent],
                "evidence": source,
            }

        initial = baseline_step(case["case_id"], batch(False, original),
                                notice=notice["source"] if notice is not None else "")
        fresh = propose(initial, batch(True, urgent))
        for field, value in fresh.items():
            _match(value, result[field], field)
    except (KeyError, IndexError, TypeError, AttributeError, ArithmeticError, RecursionError):
        raise ValueError("本轮业务输入或排程记录不完整") from None
    return fresh, snapshot


def verify_options(result, received):
    """只接受完整 options 对象、其 JSON 或精确的 brief，返回独立的本地记录副本。"""
    saved = deepcopy(result)
    fresh, _ = _replay(saved)
    ev = fresh["evaluation"]
    expected = {
        "status": fresh["status"], "brief": _brief(fresh),
        "recommended": fresh.get("recommendation"),
        "candidates": {name: {"plan": _table(fresh["candidates"][name]),
                              "report": _summary(ev["reports"][name])}
                       for name in ev["nondominated"]},
        "omitted": ev["omitted"], "note": ev["note"],
    }
    _check_response(received, expected, expected["brief"], "options")
    return saved


def verify_selection(result, choice, received):
    """只采纳计划员指定的可选策略，返回重新校验的 B0、B1 与报告。"""
    fresh, snapshot = _replay(deepcopy(result))
    selected = adopt(fresh, choice)
    text = selection_receipt(selected["case_id"], snapshot, fresh["notice"], choice,
                             selected["plan"], selected["report"])
    expected = {"status": "selected", "strategy": choice,
                "plan": _table(selected["plan"]), "report": selected["report"]}
    _check_response(received, expected, text, "select")
    return selected
