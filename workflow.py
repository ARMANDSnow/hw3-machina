"""教学案例的六步决策流程。只计算候选，采纳必须另行调用 adopt。"""
from copy import deepcopy
from scheduler.engine import solve_full, replan
from scheduler.sample import sample_case
from validation import compare, validate


def inspect_machines(case, risk=None, confirmed=False):
    """点检停用优先。教学阈值只收紧精加工权限。"""
    lines = []
    for machine in case["machines"]:
        mid = machine["machine_id"]
        signal = (risk or {}).get(mid)
        if not machine["available"] or not machine["windows"]:
            machine.update(grade=0, available=False, windows=[])
        elif signal and signal["flag"]:
            machine["reason"] = "振动预警，建议复检。仅凭模型不改变加工权限"
            if confirmed:
                machine["grade"] = min(machine["grade"], 1)
                machine["reason"] = "教学仿真复检确认精度不足，限制精加工"
        lines.append({**deepcopy(machine), "signal": signal, "rule": "MX-01"})
    return lines


def stock_check(orders, inventory):
    """按原单在先顺序预留。同一物料的库存和在途批次全局只用一次。"""
    pools, snapshots, results = {}, {}, []
    for order in orders:
        oid = order["order_id"]
        items = [r for r in inventory if r["order_id"] == oid]
        if not items:
            raise ValueError(f"MX-02 {oid} 无物料记录")
        earliest = order.get("release", 0)
        for item in items:
            material = item["material_id"]
            available = item["on_hand"] - item["reserved"] - item["pending_qc"]
            qty = item["required"]
            shipment = item["arrivals"]
            if (min(available, item["reserved"], item["pending_qc"]) < 0 or qty <= 0
                    or len({s["lot_id"] for s in shipment}) != len(shipment)
                    or any(s["qty"] <= 0 for s in shipment)):
                raise ValueError(f"MX-02 {oid} 库存或批次非法")
            if snapshots.setdefault(material, (available, shipment)) != (available, shipment):
                raise ValueError("MX-02 同一物料的库存快照不一致")
            lots = pools.setdefault(material, [[0, available, "在库"]] + sorted(
                [s["eta"], s["qty"], s["lot_id"]] for s in shipment if s["eta"] is not None))
            allocations = []
            for lot in lots:
                used = min(qty, lot[1])
                if used:
                    lot[1] -= used
                    qty -= used
                    earliest = max(earliest, lot[0])
                    allocations.append({"lot": lot[2], "qty": used, "eta": lot[0]})
            if qty:
                raise ValueError(f"MX-02 {oid} {material} 缺 {qty} 件且无确定到货批次")
            results.append(dict(order_id=oid, material=material, allocations=allocations,
                                state="预计齐套" if any(a["eta"] for a in allocations) else "齐套"))
        order["release"] = earliest
        for row in results:
            if row["order_id"] == oid:
                row["release"] = earliest
    return results


def prepare(case, orders, tooling):
    records = {r["op_id"]: r for r in tooling}
    if len(records) != len(tooling):
        raise ValueError("MX-03 工装记录重复")
    pool = []
    for order in orders:
        for op in order["operations"]:
            oid = op["op_id"]
            r = records.get(oid)
            if (not r or not all(r.get(k) for k in ("program", "required_version", "fixture_id", "tool_id"))
                    or r["required_version"] != r["approved_version"]
                    or min(r["tool_qty"], r["fixture_qty"]) < 1 or r["operation"] != op["name"]):
                raise ValueError(f"MX-03 {oid} 工装、工艺或程序版本异常")
            eligible = [m["machine_id"] for m in case["machines"]
                        if m["available"] and m["grade"] >= op["grade"] and m["machine_id"] in op["machines"]]
            if not eligible:
                raise ValueError(f"MX-03 {oid} 无合格机床")
            pool.append(dict(op_id=oid, machines=eligible, program=r["program"],
                             version=r["approved_version"], setup_rule="MX-04"))
    return pool


def baseline_step(case_id, materials, risk=None, notice=None, confirmed=False):
    if risk and case_id != "health":
        raise ValueError("振动教学信号仅适用于 health 场景")
    if confirmed and not (risk or {}).get("M3", {}).get("flag"):
        raise ValueError("复检教学变体要求先有 M3 振动预警")
    if case_id not in ("teacher", "conflict", "health"):
        raise ValueError("未登记的案例")
    case = sample_case(case_id == "conflict")
    case["case_id"] = case_id
    if case_id == "health":
        # 独立教学变体，M4 已复检合格。M3 风险收紧后可改派。
        case["machines"][-1].update(available=True, grade=2, reason="复检正常",
                                    windows=[[0, case["horizon"]]])
    if notice:
        from knowledge import apply_notice
        case, source = apply_notice(case, notice)
    else:
        source = None
    inspections = inspect_machines(case, risk, confirmed)
    case["inventory"] = deepcopy(materials["inventory"])
    case["tooling"] = deepcopy(materials["tooling"])
    # WO103 的实际释放时间必须由本次库存响应得出。
    for order in case["orders"]:
        order["release"] = 0
    stocks = stock_check(case["orders"], case["inventory"])
    pool = prepare(case, case["orders"], case["tooling"])
    baseline = solve_full(case)
    report = validate(case, baseline)
    if not report["valid"]:
        raise ValueError(f"全量排程未通过校验 {report['errors']}")
    return {"case": case, "inspections": inspections, "notice": source, "stock": stocks,
            "ready": pool, "baseline": baseline, "baseline_report": report,
            "sources": [materials["evidence"]], "status": "baseline"}


def propose(initial, urgent):
    """急单只在事件到达后参与资源分配。保留初始任务池和原计划。"""
    if initial["status"] != "baseline":
        raise ValueError("只接受已校验的全量方案")
    result = deepcopy(initial)
    case, baseline = result["case"], result["baseline"]
    if urgent["evidence"]["snapshot"] != initial["sources"][0]["snapshot"]:
        raise ValueError("业务快照已改变，不能直接沿用旧计划")
    result["sources"].append(urgent["evidence"])
    for field in ("inventory", "tooling"):
        case[field].extend(urgent[field])
    event = case["event"]
    orders = case["orders"] + [event["order"]]
    result["stock"] = stock_check(orders, case["inventory"])
    result["ready"] = prepare(case, orders, case["tooling"])
    plans = {s: replan(case, baseline, event, s) for s in ("urgent", "protect", "stable")}
    evaluation = compare(case, baseline, plans, event)
    options = evaluation["nondominated"]
    result.update(candidates=plans, evaluation=evaluation,
                  status="awaiting_choice" if options else "blocked")
    if options:
        metrics = {s: evaluation["reports"][s]["metrics"] for s in options}
        # 默认提示先看总延期分钟最低的方案，绝不自动采纳。
        best = min(options, key=lambda s: (metrics[s]["urgent_delay"] + metrics[s]["original_delay"],
                                           metrics[s]["urgent_delay"], metrics[s]["change_count"]))
        result["recommendation"] = {"strategy": best,
                                    "reason": "优先总延期分钟最少，同分再比较急单延期和变更道数。"}
    return result


def adopt(result, strategy):
    if result["status"] != "awaiting_choice" or strategy not in result["evaluation"]["nondominated"]:
        raise ValueError("MX-06 只能选择本次已校验且未被合并的候选")
    case = result["case"]
    # 采用前从资源行重新计算齐套时间和准备结果，缺少原始证据时不能沿用旧结论。
    sources = result.get("sources", [])
    if (len(sources) != 2 or not sources[0].get("snapshot")
            or sources[0]["snapshot"] != sources[1].get("snapshot")):
        raise ValueError("MX-06 库存和工装快照缺失或版本不一致")
    orders = case["orders"] + [case["event"]["order"]]
    review = deepcopy(orders)
    for order in review[:-1]:
        order["release"] = 0
    review[-1]["release"] = case["event"]["at"]
    inventory, tooling = case.get("inventory"), case.get("tooling")
    if not inventory or not tooling:
        raise ValueError("MX-06 采纳需提供本次库存和工装记录")
    if (stock_check(review, inventory) != result.get("stock") or review != orders
            or prepare(case, review, tooling) != result.get("ready")):
        raise ValueError("MX-06 物料齐套或生产准备已发生变化，需重新排程")
    baseline = solve_full(case)
    if baseline != result["baseline"]:
        raise ValueError("MX-06 全量基线已变化，请重新生成")
    plans = {s: replan(case, baseline, case["event"], s) for s in ("urgent", "protect", "stable")}
    if plans != result["candidates"]:
        raise ValueError("MX-06 方案内容已改变，请重新生成")
    verified = compare(case, baseline, plans, case["event"])
    if verified != result["evaluation"] or verified["baseline"] != result["baseline_report"] or strategy not in verified["nondominated"]:
        raise ValueError("MX-06 候选或校验已变化，请重新生成")
    return {"status": "selected", "case_id": case["case_id"], "strategy": strategy,
            "baseline": baseline, "plan": plans[strategy],
            "report": verified["reports"][strategy], "rule": "MX-06"}
