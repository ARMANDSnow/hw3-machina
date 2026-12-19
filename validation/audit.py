"""所有时间以相对计划起点的整数分钟表示，资源占用按 [起点, 终点) 检查。"""

from collections import defaultdict
from statistics import pstdev


# 均为最小化指标。仅比较同一事件、同一基线、校验通过的候选。
OBJECTIVES = {
    "urgent_delay": "急单延期分钟",
    "original_late_count": "原单延期数",
    "original_delay": "原单总延期分钟",
    "change_count": "原工序变更数",
    "moved_minutes": "原工序累计偏移分钟",
    "makespan": "总工期分钟",
}


def _audit_slot(row):
    return row["machine_id"], row["start"], row["end"]


def _issue(code, message, row=None, **context):
    if row:
        context.update({k: row[k] for k in ("op_id", "machine_id", "order_id") if k in row})
    return {"code": code, "message": message, **context}


def _inventory_checks(orders, rows, inventory, errors):
    """每个物料号只有一份可用库存，同批在途不能被多个工单重复领取。"""
    pools, demand = {}, defaultdict(list)
    active = {o["order_id"]: rows[o["operations"][0]["op_id"]] for o in orders}
    seen = set()
    for item in inventory:
        oid, key = item["order_id"], item["material_id"]
        if oid not in active:
            continue
        seen.add(oid)
        stock = item["on_hand"] - item["reserved"] - item["pending_qc"]
        arrivals = {a["lot_id"]: (a["eta"], a["qty"]) for a in item["arrivals"]}
        if (len(arrivals) != len(item["arrivals"]) or item["required"] <= 0
                or min(stock, item["reserved"], item["pending_qc"]) < 0
                or any(a["qty"] <= 0 for a in item["arrivals"])
                or pools.setdefault(key, (stock, arrivals)) != (stock, arrivals)):
            errors.append(_issue("STOCK_SNAPSHOT", f"{key} 批次重复、数量异常或库存快照不一致", active[oid]))
            continue
        demand[key].append((active[oid]["start"], oid, item["required"]))
    for oid in sorted(active.keys() - seen):
        errors.append(_issue("NO_STOCK", "缺少工单用料记录", active[oid]))
    for key, needs in demand.items():
        stock, arrivals = pools[key]
        used = 0
        for start, oid, qty in sorted(needs):
            used += qty
            supplied = stock + sum(q for eta, q in arrivals.values() if eta is not None and eta <= start)
            if supplied < used:
                errors.append(_issue("STOCK_SHORT", f"{key} 开工时累计缺少 {used - supplied} 件", active[oid]))


def _tooling_checks(rows, tooling, expected, errors):
    by_id = {t["op_id"]: t for t in tooling}
    if len(by_id) != len(tooling):
        errors.append(_issue("TOOL_SNAPSHOT", "同一道工序有重复的工装记录"))
    capacity, timeline = {}, defaultdict(list)
    for oid, row in rows.items():
        spec = by_id.get(oid)
        if not spec:
            errors.append(_issue("NO_TOOLING", "缺少工序准备记录", row))
            continue
        if (not spec.get("program") or not spec.get("required_version")
                or spec["required_version"] != spec.get("approved_version")):
            errors.append(_issue("PROGRAM", "数控程序缺失或批准版本与要求不一致", row))
        if "operation" in spec and spec["operation"] != expected[oid][1].get("name"):
            errors.append(_issue("PROGRAM", "工装记录中的工艺与工序不符", row))
        for kind in ("tool", "fixture"):
            resource = (kind, spec[kind + "_id"])
            qty = spec[kind + "_qty"]
            if not resource[1] or capacity.setdefault(resource, qty) != qty:
                errors.append(_issue("TOOL_SNAPSHOT", "刀夹具编号缺失或数量不一致", row))
                continue
            timeline[resource].extend([(row["setup_start"], 1, oid), (row["end"], -1, oid)])
    for resource, points in timeline.items():
        in_use = 0
        for minute, delta, oid in sorted(points):  # 同一时刻先归还，再占用
            in_use += delta
            if delta > 0 and in_use > capacity[resource]:
                errors.append(_issue("TOOL_CAPACITY", f"{resource[1]} 在第 {minute} 分钟数量不足", rows[oid]))


def _machine_checks(case, machines, rows, errors):
    grouped = defaultdict(list)
    for row in rows.values():
        grouped[row["machine_id"]].append(row)
    loads = {}
    for mid, machine in machines.items():
        timeline = sorted(grouped[mid], key=lambda r: (r["start"], r["end"]))
        prev, run, setup = None, 0, 0
        for row in timeline:
            start, end, begin = row["start"], row["end"], row["setup_start"]
            expected = case["setup"] if prev and prev["order_id"] != row["order_id"] else 0
            if start - begin != expected:
                errors.append(_issue("SETUP", f"应预留 {expected} 分钟换型，实际 {start - begin} 分钟", row))
            if prev and prev["end"] > begin:
                errors.append(_issue("OVERLAP", f"机床与 {prev['op_id']} 的占用冲突，含换型时间",
                                     row, previous=prev["op_id"]))
            if not any(a <= begin and end <= b for a, b in machine["windows"]):
                errors.append(_issue("WINDOW", "换型或加工超出设备可用时间窗", row))
            run += end - start
            setup += expected
            prev = row
        capacity = sum(max(0, min(case["horizon"], b) - max(0, a))
                       for a, b in machine["windows"]) if machine["available"] else 0
        loads[mid] = {"available": capacity, "processing": run, "setup": setup,
                      "utilization": run / capacity if capacity else None}
    return loads


def _local_scope(orders, old, rows, errors):
    """从实际工序和基线重建 MX-05 的局部调整范围，不依赖求解器标注。"""
    prior = {}
    for order in orders:
        steps = order["operations"]
        for prev, op in zip(steps, steps[1:]):
            prior[op["op_id"]] = prev["op_id"]
    # 工艺边和机床边都从较早开工的工序指向较晚者，按开工时间扫描即可传播。
    affected, machines, last = set(), set(), {}
    for row in sorted(rows.values(), key=lambda r: r["start"]):
        oid, mid = row["op_id"], row["machine_id"]
        if oid not in old:
            machines.add(mid)
            continue
        if mid != old[oid]["machine_id"]:
            errors.append(_issue("LOCAL_MACHINE", "局部重排改变了原工序机床", row))
        if old[oid]["start"] <= last.get(mid, -1):
            errors.append(_issue("LOCAL_SEQUENCE", "局部重排改变了原机床队列的相对顺序", row))
        last[mid] = old[oid]["start"]
        if mid in machines or prior.get(oid) in affected:
            affected.add(oid)
            machines.add(mid)
    return affected


def _changes(orders, baseline, event, plan, rows, errors):
    at = event["at"]
    old = {r["op_id"]: r for r in baseline["operations"]}
    scope = set(plan["scope"]) if "scope" in plan else None
    if plan.get("strategy") not in ("global_urgent", "global_protect", "global_stable"):
        local = _local_scope(orders, old, rows, errors)
        scope = local if scope is None else scope & local
    changes, frozen = [], []
    for oid, row in rows.items():
        before = old.get(oid)
        if before and before["setup_start"] <= at:
            frozen.append(oid)
            if _audit_slot(row) != _audit_slot(before) or row["setup_start"] != before["setup_start"]:
                errors.append(_issue("FROZEN", "已完工、已开工或已开始换型的工序被移动", row))
        elif row["setup_start"] < at:
            errors.append(_issue("BEFORE_EVENT", "新排任务的换型或加工早于事件时刻", row))
        if not before:
            continue
        changed = _audit_slot(row) != _audit_slot(before)
        if changed:
            changes.append({"op_id": oid, "before": before, "after": row,
                            "delta_minutes": row["start"] - before["start"]})
        if (scope is not None and oid not in scope
                and (changed or row["setup_start"] != before["setup_start"])):
            errors.append(_issue("OUT_OF_SCOPE", "变动越出允许调整的工序范围", row))
    return changes, sorted(frozen)


def _indicators(orders, urgent_id, rows, loads, changes, frozen, warnings, errors):
    ends, delays = {}, {}
    for order in orders:
        oid = order["order_id"]
        finish = max(rows[op["op_id"]]["end"] for op in order["operations"])
        ends[oid] = finish
        late = max(0, finish - order["due"])
        delays[oid] = late
        if late:
            hard = order.get("hard_due", False)
            target = errors if hard else warnings
            target.append(_issue("HARD_DUE" if hard else "LATE", f"{oid} 预计超期 {late} 分钟",
                                 order_id=oid, finish=finish, due=order["due"], delay=late))
    old_delays = [v for k, v in delays.items() if k != urgent_id]
    old_count = sum(r["order_id"] != urgent_id for r in rows.values())
    n_movable = old_count - len(frozen)
    usable = [v for v in loads.values() if v["available"]]
    total_capacity = sum(v["available"] for v in usable)
    return {
        "makespan": max(ends.values()),
        "order_end": ends, "order_delay": delays,
        "on_time_count": sum(d == 0 for d in delays.values()), "order_count": len(orders),
        "on_time_rate": sum(d == 0 for d in delays.values()) / len(orders),
        "original_on_time_rate": old_delays.count(0) / len(old_delays) if old_delays else None,
        "urgent_delay": delays.get(urgent_id, 0),
        "original_late_count": sum(d > 0 for d in old_delays),
        "original_delay": sum(old_delays),
        "original_op_count": old_count, "change_count": len(changes),
        "change_rate": len(changes) / old_count if old_count else None,
        "movable_change_rate": len(changes) / n_movable if n_movable else None,
        "moved_minutes": sum(abs(c["delta_minutes"]) for c in changes),
        "machine_changes": sum(c["before"]["machine_id"] != c["after"]["machine_id"] for c in changes),
        "utilization": sum(v["processing"] for v in usable) / total_capacity if usable else None,
        "load_std": pstdev(v["utilization"] for v in usable) if usable else None,
        "setup_minutes": sum(v["setup"] for v in usable), "machine_load": loads,
    }


def validate(case, plan, baseline=None, event=None):
    """复算基线或插单计划。无有效方案时不发布指标，避免把缺工序误算为工期缩短。"""
    errors, warnings = [], []
    result = {"valid": False, "errors": errors, "warnings": warnings,
              "metrics": {}, "changes": [], "frozen": []}
    orders = list(case["orders"])
    urgent_id = None
    if baseline is not None:
        event = event or case.get("event")
        if not validate(case, baseline)["valid"]:
            errors.append(_issue("INVALID_BASELINE", "基线未通过独立校验，不能用于插单"))
            return result
        if not event or type(event.get("at")) is not int or not 0 <= event["at"] < case["horizon"]:
            errors.append(_issue("EVENT_TIME", "缺少插单事件或事件时刻超出计划期"))
            return result
        orders.append(event["order"])
        urgent_id = event["order"]["order_id"]
    elif event is not None:
        errors.append(_issue("NO_BASELINE", "插单校验必须携带原计划"))
        return result
    if plan.get("status", "feasible") not in {"feasible", "optimal"}:
        errors.append(_issue("NO_PLAN", plan.get("reason") or "未提供可行排程"))
        return result

    machines = {m["machine_id"]: m for m in case["machines"]}
    expected = {op["op_id"]: (order, op) for order in orders for op in order["operations"]}
    if (not orders or any(not o["operations"] for o in orders)
            or len(expected) != sum(len(o["operations"]) for o in orders)
            or len(orders) != len({o["order_id"] for o in orders})
            or len(machines) != len(case["machines"])):
        errors.append(_issue("CASE_IDS", "输入任务为空或工单、工序、机床编号重复"))
        return result
    rows = {}
    for row in plan.get("operations", []):
        oid = row.get("op_id")
        if oid not in expected:
            errors.append(_issue("EXTRA", "存在不属于本次任务池的工序", row))
            continue
        if oid in rows:
            errors.append(_issue("DUPLICATE", "工序重复排入计划", row))
            continue
        if any(type(row.get(key)) is not int for key in ("setup_start", "start", "end")):
            errors.append(_issue("TIME", "换型、开工、完工时间必须为整数分钟", row))
            continue
        order, op = expected[oid]
        rows[oid] = row
        start, end = row["start"], row["end"]
        if row.get("order_id") != order["order_id"]:
            errors.append(_issue("ORDER", "工序与所属工单不符", row))
            continue
        if not 0 <= row["setup_start"] <= start < end <= case["horizon"]:
            errors.append(_issue("HORIZON", "换型或加工时间非法，或超出计划期", row))
        if end - start != op["duration"]:
            errors.append(_issue("DURATION", f"整批加工应持续 {op['duration']} 分钟", row))
        if order.get("release") is None or start < order["release"]:
            errors.append(_issue("MATERIAL", "开工早于齐套时刻或缺少预计到货时间", row))
        machine = machines.get(row.get("machine_id"))
        if not machine or not machine["available"]:
            errors.append(_issue("UNAVAILABLE", "机床不存在或被停用", row))
        elif row["machine_id"] not in op["machines"] or machine["grade"] < op["grade"]:
            errors.append(_issue("CAPABILITY", "机床不支持该工艺或达不到精度等级", row))

    for oid in sorted(expected.keys() - rows.keys()):
        errors.append(_issue("MISSING", "计划漏排必需工序", op_id=oid))
    if any(e["code"] in {"ORDER", "TIME", "MISSING", "UNAVAILABLE"} for e in errors):
        return result
    for order in orders:
        previous = None
        for op in order["operations"]:
            row = rows[op["op_id"]]
            if previous and row["start"] < previous["end"]:
                errors.append(_issue("PRECEDENCE", f"开工早于前置工序 {previous['op_id']} 完工", row))
            previous = row
    loads = _machine_checks(case, machines, rows, errors)
    if "inventory" in case:
        _inventory_checks(orders, rows, case["inventory"], errors)
    if "tooling" in case:
        _tooling_checks(rows, case["tooling"], expected, errors)
    if baseline is not None:
        result["changes"], result["frozen"] = _changes(orders, baseline, event, plan, rows, errors)
    metrics = _indicators(orders, urgent_id, rows, loads, result["changes"], result["frozen"], warnings, errors)
    if not errors:
        result.update(valid=True, metrics=metrics)
    return result


def compare(case, baseline, candidates, event=None):
    """对调用方传入的候选作非支配筛选。保留所有原始校验记录及每项淘汰原因。"""
    base = validate(case, baseline)
    reports, omitted, vectors, signatures = {}, {}, {}, {}
    for name, plan in candidates.items():
        report = reports[name] = validate(case, plan, baseline, event)
        if not report["valid"]:
            omitted[name] = "未通过校验：" + report["errors"][0]["message"]
            continue
        metrics = report["metrics"]
        metrics["makespan_delta"] = metrics["makespan"] - base["metrics"]["makespan"]
        metrics["newly_late"] = [k for k, d in base["metrics"]["order_delay"].items()
                                 if d == 0 and metrics["order_delay"][k] > 0]
        signature = tuple(sorted((r["op_id"], _audit_slot(r)) for r in plan["operations"]))
        if signature in signatures:
            omitted[name] = f"与 {signatures[signature]} 的工序分配和时间完全相同"
            continue
        signatures[signature] = name
        vectors[name] = tuple(metrics[key] for key in OBJECTIVES)
    for name, values in vectors.items():
        for other, alternative in vectors.items():
            if values != alternative and all(a <= b for a, b in zip(alternative, values)):
                better = "、".join(title for title, a, b in zip(OBJECTIVES.values(), alternative, values)
                                  if a < b)
                omitted[name] = f"{other} 的{better}更低，其余比较指标均不更差"
                break
    return {"baseline": base, "reports": reports, "objectives": dict(OBJECTIVES),
            "nondominated": [name for name in vectors if name not in omitted], "omitted": omitted,
            "note": "仅在已生成且校验通过的候选中比较，未证明覆盖全局帕累托前沿。"}
