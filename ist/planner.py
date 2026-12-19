"""以固定样例为输入，外部查询回包须按需传入。"""
import json
from ist.receipt import selection_receipt
from workflow import baseline_step, propose, adopt


def _record(value, key):
    data = json.loads(value) if isinstance(value, str) else value
    if not isinstance(data, dict) or not data.get("snapshot") or not isinstance(data.get(key), list):
        raise ValueError("需要含 snapshot 和 " + key + " 的工具返回对象")
    return data


def _clock(minutes):
    day, minute = (minutes + 480) // 1440, (minutes + 480) % 1440
    return f"D{day+1} {minute//60:02d}:{minute%60:02d}"


def _table(plan):
    return [[r["machine_id"], r["op_id"], _clock(r["start"]), _clock(r["end"])]
            for r in plan["operations"]]


def _summary(report):
    if not report["valid"]:
        return {"valid": False, "errors": report["errors"]}
    keys = ["makespan", "change_count", "change_rate", "moved_minutes", "urgent_delay",
            "original_delay", "on_time_count", "order_count", "utilization", "load_std"]
    return {"valid": True, **{k: report["metrics"][k] for k in keys}}


def _brief(decision):
    """把最关键的校验数字放在平台的短预览内。"""
    review = decision["evaluation"]
    base = decision["baseline_report"]["metrics"]
    lines = []
    if decision["notice"]:
        n = decision["notice"]
        lines.append(f'{n["notice_id"]} {n["version"]} · {n["machine_id"]} 维护 '
                     f'{_clock(n["start"])} 至 {_clock(n["end"])}')
    lines.append(f'B0 校验通过 · 工期 {base["makespan"]} 分钟 · 按期 '
                 f'{base["on_time_count"]}/{base["order_count"]}')
    urgent = decision["case"]["event"]["order"]["order_id"]
    names = {"urgent": "急件优先", "protect": "保护承诺", "stable": "最少改动"}
    choices = review["nondominated"]
    if choices:
        frozen = review["reports"][choices[0]]["frozen"]
        lines.append("MX-05 冻结清单仅含 " + ("、".join(frozen) or "无"))
    for strategy in review["nondominated"]:
        m = review["reports"][strategy]["metrics"]
        lines.append(f'{names[strategy]} ({strategy}) 校验通过 · {urgent} {_clock(m["order_end"][urgent])} 完工'
                     f' · 按期 {m["on_time_count"]}/{m["order_count"]} · 工期 {m["makespan"]} 分钟'
                     f' · 变更 {m["change_rate"]:.0%} · 累计移动 {m["moved_minutes"]} 分钟'
                     f' · 急件延期 {m["urgent_delay"]} 分钟 · 原单延期 {m["original_delay"]} 分钟')
    lines.append("MX-06 仅可选择 " + " / ".join(choices) + "，请计划员确认。"
                 if choices else "没有通过校验的可用方案。")
    return "\n".join(lines)


def main(case_id: str, stage: str, inventory_json: str, tooling_json: str,
         choice: str = "", notice: str = ""):
    """按编号重算同一教学样例。stage 是 inspect、stock、prepare、full、options 或 select。"""
    inventory = _record(inventory_json, "inventory")
    tooling = _record(tooling_json, "tooling")
    if inventory["snapshot"] != tooling["snapshot"]:
        raise ValueError("资源版本不一致")
    if stage not in ("inspect", "stock", "prepare", "full", "options", "select"):
        raise ValueError("未定义的处理阶段")
    if case_id not in ("teacher", "conflict"):
        raise ValueError("仅接受 teacher 或 conflict")
    if choice and stage != "select":
        raise ValueError("先展示候选，再显式选择")
    def batch(urgent):
        return {"inventory": [i for i in inventory["inventory"] if (i["order_id"] == "WO104") == urgent],
                "tooling": [t for t in tooling["tooling"] if t["op_id"].startswith("WO104-") == urgent],
                "evidence": {"snapshot": inventory["snapshot"]}}
    initial = baseline_step(case_id, batch(False), notice=notice)
    if stage in ("inspect", "stock", "prepare"):
        return {"inspect": initial["inspections"], "stock": initial["stock"],
                "prepare": initial["ready"]}[stage]
    if stage == "full":
        return {"status": "baseline", "plan": _table(initial["baseline"]),
                "report": _summary(initial["baseline_report"]), "notice": initial["notice"]}
    decision = propose(initial, batch(True))
    if stage == "select":
        selected = adopt(decision, choice)
        receipt = selection_receipt(case_id, inventory["snapshot"], initial["notice"],
                                    choice, selected["plan"], selected["report"])
        return {"status": selected["status"], "strategy": choice,
                "receipt": receipt,
                "plan": _table(selected["plan"]), "report": selected["report"]}
    assessment = decision["evaluation"]
    return {"status": decision["status"], "brief": _brief(decision),
            "recommended": decision.get("recommendation"),
            "candidates": {s: {"plan": _table(decision["candidates"][s]),
                               "report": _summary(assessment["reports"][s])}
                           for s in assessment["nondominated"]},
            "omitted": assessment["omitted"], "note": assessment["note"]}
