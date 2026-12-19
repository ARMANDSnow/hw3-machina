"""Seeded local workshop simulations. From hw3, run python -m experiments.workshop."""
from collections import Counter
from hashlib import sha256
import json
import platform
from random import Random
from statistics import mean, median
from time import perf_counter

from scheduler.engine import replan, solve_full
from validation import compare, validate
from workflow import inspect_machines, prepare, stock_check


SIZES = ((12, 30), (20, 100))
SEEDS = tuple(range(202600, 202610))
LIMIT = 1200
POLICIES = ("urgent", "protect", "stable")
DAY, SHIFT, HORIZON, SETUP = 1440, 960, 7 * 1440, 30
EVENT = DAY + 120
CELLS = ("车", "铣", "钻")
# Each entry supplies the machine family, process and minimum precision grade.
ROUTES = (
    ("轴套", (("车", "粗车", 1), ("车", "精车", 2))),
    ("法兰盘", (("车", "粗车", 1), ("钻", "钻孔", 1), ("铣", "精铣", 2))),
    ("传动轴", (("车", "粗车", 1), ("铣", "铣键槽", 1), ("钻", "钻孔", 1), ("车", "精车", 2))),
    ("支架", (("铣", "粗铣", 1), ("钻", "钻孔", 1), ("钻", "镗孔", 2), ("铣", "精铣", 2), ("钻", "攻丝", 1))),
    ("连接座", (("车", "粗车", 1), ("铣", "粗铣", 1), ("钻", "钻孔", 1), ("车", "精车", 2),
              ("钻", "铰孔", 2), ("铣", "精铣", 2))),
)
EXPRESS = ("急件衬套", (("车", "精车", 2), ("铣", "精铣", 2)))


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _machines(count, rng):
    result = []
    for i in range(count):
        service_day = rng.randint(1, 5)
        pause = rng.randrange(120, 601, 30)
        windows = []
        for d in range(7):
            lo = d * DAY
            if d == service_day:
                windows.extend([[lo, lo + pause], [lo + pause + 120, lo + SHIFT]])
            else:
                windows.append([lo, lo + SHIFT])
        result.append(dict(machine_id=f"M{i+1:02d}", cell=CELLS[i % 3], grade=1 + (i // 3) % 2,
                           windows=windows, available=i != 0, reason="正常" if i else "主轴异常停用"))
    return result


def _inventory(orders, urgent, rng):
    """All original jobs of a product share exactly one stock snapshot and two incoming lots."""
    result = []
    for part, _ in (*ROUTES, EXPRESS):
        group = [o for o in [*orders, urgent] if o["name"] == part]
        if not group:
            continue
        demand = sum(o["quantity"] for o in group)
        if part == EXPRESS[0]:
            available = 0
            deliveries = [(EVENT + rng.choice((30, 60, 90)), demand)]
        else:
            available = demand // 2
            first = (demand - available) // 2
            deliveries = [(rng.randrange(300, 601, 30), first),
                          (DAY + rng.randrange(0, 181, 30), demand - available - first)]
        reserved, qc = rng.randint(0, 3), rng.randint(0, 2)
        for order in group:
            result.append(dict(order_id=order["order_id"], material_id="毛坯-" + part,
                               on_hand=available + reserved + qc, reserved=reserved, pending_qc=qc,
                               required=order["quantity"],
                               arrivals=[dict(lot_id=f"{part}-{i}", eta=t, qty=q)
                                         for i, (t, q) in enumerate(deliveries, 1)]))
    return result


def make_case(machine_count, order_count, seed):
    """Generate a prepared, entirely synthetic input. Never sample again based on feasibility."""
    if (machine_count, order_count) not in SIZES:
        raise ValueError("unsupported workshop size")
    rng = Random(seed)
    machines = _machines(machine_count, rng)
    case = dict(case_id=f"workshop-{machine_count}-{order_count}-{seed}", machines=machines,
                setup=SETUP, horizon=HORIZON, orders=[], tooling=[])
    inspect_machines(case)
    # Each installed fixture or tool can serve one machine at a time. An ordinary part
    # lacks a fixture at one station of each family. The urgent part uses standard fixtures.
    holders = {}
    for part, route in (*ROUTES, EXPRESS):
        for cell in sorted({step[0] for step in route}):
            compatible = [m for m in machines if m["cell"] == cell]
            if part != EXPRESS[0]:
                compatible.remove(rng.choice([m for m in compatible if m["available"]]))
            holders[part, cell] = compatible

    def order(oid, product, due, release):
        name, route = product
        qty = rng.randint(4, 10)
        ops = []
        for i, (cell, process, grade) in enumerate(route, 1):
            op_id = f"{oid}-{i}"
            equipped = holders[name, cell]
            duration = 20 + qty * rng.choice((10, 15, 20))
            ops.append(dict(op_id=op_id, name=process, grade=grade, duration=duration,
                            machines=[m["machine_id"] for m in equipped]))
            version = f"v{rng.randint(1, 4)}"
            case["tooling"].append(dict(
                op_id=op_id, operation=process, tool_id="刀具-" + process,
                tool_qty=sum(m["available"] and m["grade"] >= grade for m in machines if m["cell"] == cell),
                fixture_id=f"夹具-{name}-{cell}", fixture_qty=sum(m["available"] for m in equipped),
                program="NC-" + op_id, required_version=version, approved_version=version))
        return dict(order_id=oid, name=name, quantity=qty, release=release, due=due, operations=ops)

    for i in range(order_count):
        due_day = rng.randint(1, 4) + int(order_count == 100)
        due = due_day * DAY + rng.choice((480, 720, 960))
        case["orders"].append(order(f"WO{i+1:03d}", rng.choice(ROUTES), due, 0))
    urgent = order("EXPRESS", EXPRESS, EVENT + 480, EVENT)
    case["event"] = {"at": EVENT, "order": urgent}
    case["inventory"] = _inventory(case["orders"], urgent, rng)
    # The urgent material is independent and reserved after the original orders.
    stock_check(case["orders"], case["inventory"])
    stock_check([urgent], case["inventory"])
    prepare(case, [*case["orders"], urgent], case["tooling"])
    return case


def _input_summary(case):
    machines, orders = case["machines"], case["orders"]
    urgent = case["event"]["order"]
    return dict(case_sha256=_digest(case), original_operations=sum(len(o["operations"]) for o in orders),
                operations_per_order=dict(sorted(Counter(str(len(o["operations"])) for o in orders).items())),
                waiting_for_stock=sum(o["release"] > 0 for o in orders),
                active_machines=sum(m["available"] for m in machines),
                available_minutes=sum(b-a for m in machines for a, b in m["windows"]),
                urgent_release=urgent["release"], urgent_due=urgent["due"],
                urgent_processing_minutes=sum(op["duration"] for op in urgent["operations"]))


def _milliseconds(start):
    return round((perf_counter() - start) * 1000, 3)


def _summary(plan, report, elapsed):
    row = dict(status=plan["status"], valid=report["valid"], solve_ms=elapsed,
               errors=dict(Counter(e["code"] for e in report["errors"])),
               warnings=dict(Counter(e["code"] for e in report["warnings"])))
    if "examined" in plan:
        row.update(examined=plan["examined"], truncated=plan["truncated"], scope=len(plan["scope"]))
    if not report["valid"]:
        row["reason"] = plan["reason"].split("：")[0] or report["errors"][0]["message"]
        return row
    metrics = report["metrics"]
    fields = ("makespan", "on_time_count", "order_count", "original_late_count", "original_delay",
              "original_op_count", "change_count", "change_rate", "moved_minutes", "machine_changes",
              "setup_minutes", "utilization")
    row.update({k: metrics[k] for k in fields}, plan_sha256=_digest(plan["operations"]))
    if "examined" in plan:
        row.update(frozen=len(report["frozen"]), movable_change_rate=metrics["movable_change_rate"],
                   newly_late=len(metrics["newly_late"]), makespan_delta=metrics["makespan_delta"],
                   urgent_delay=metrics["urgent_delay"], urgent_end=metrics["order_end"]["EXPRESS"])
    return row


def benchmark(case, limit=LIMIT):
    """Use the original dispatcher, three separate searches, and the independent audit."""
    result = _input_summary(case)
    start = perf_counter()
    baseline = solve_full(case)
    elapsed = _milliseconds(start)
    start = perf_counter()
    report = validate(case, baseline)
    result["baseline_validation_ms"] = _milliseconds(start)
    result["full"] = _summary(baseline, report, elapsed)
    if not report["valid"]:
        for policy in POLICIES:
            result[policy] = dict(status="skipped", valid=None, reason="原计划不可用")
        return result
    plans, timings = {}, {}
    for policy in POLICIES:
        start = perf_counter()
        plans[policy] = replan(case, baseline, case["event"], policy, limit=limit)
        timings[policy] = _milliseconds(start)
    start = perf_counter()
    evaluation = compare(case, baseline, plans, case["event"])
    result["comparison_ms"] = _milliseconds(start)
    result["nondominated"] = evaluation["nondominated"]
    result["omitted"] = evaluation["omitted"]
    for policy in POLICIES:
        result[policy] = _summary(plans[policy], evaluation["reports"][policy], timings[policy])
    return result


def aggregate(runs, policy):
    rows = [run[policy] for run in runs]
    elapsed = [r["solve_ms"] for r in rows if r["status"] != "skipped"]
    valid = [r for r in rows if r["valid"]]
    attempts = len(elapsed)
    fields = ("makespan", "original_late_count", "original_delay", "change_count", "change_rate",
              "moved_minutes", "utilization", "urgent_delay", "newly_late", "makespan_delta")
    result = dict(status_counts=dict(Counter(r["status"] for r in rows)), validated=len(valid),
                  attempted=attempts, failure_rate=round((attempts - len(valid)) / attempts, 6) if attempts else None,
                  rejected_plans=sum(r["status"] == "feasible" and not r["valid"] for r in rows),
                  mean_valid={k: round(mean(r[k] for r in valid), 6) for k in fields if valid and k in valid[0]})
    if elapsed:
        result.update(solve_ms=dict(mean=round(mean(elapsed), 3), median=round(median(elapsed), 3),
                                    maximum=max(elapsed)))
    if policy != "full":
        result.update(truncated=sum(r.get("truncated", False) for r in rows),
                      total_examined=sum(r.get("examined", 0) for r in rows),
                      urgent_on_time=sum(r["urgent_delay"] == 0 for r in valid))
    return result


def experiment():
    groups = []
    started = perf_counter()
    for machines, orders in SIZES:
        runs = [{"seed": seed, **benchmark(make_case(machines, orders, seed))} for seed in SEEDS]
        groups.append(dict(machines=machines, original_orders=orders, runs=runs,
                           summary={p: aggregate(runs, p) for p in ("full", *POLICIES)}))
    environment = dict(python=platform.python_version(), os=platform.system(), architecture=platform.machine(),
                       workers=1, elapsed_seconds=round(perf_counter() - started, 3))
    if platform.system() in ("Darwin", "Linux"):
        import resource
        divisor = 1024 ** 2 if platform.system() == "Darwin" else 1024
        environment["process_peak_rss_mib"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / divisor, 2)
    return {
        "scope": "本机教学仿真，仅调用 Python 规则派工、局部插单及独立校验，不包含 IST、网络或真实工厂记录。",
        "reproduce": "python -m experiments.workshop",
        "environment": environment, "seeds": list(SEEDS), "limit_per_strategy": LIMIT,
        "horizon_minutes": HORIZON, "setup_minutes": SETUP, "event_minute": EVENT,
        "assumptions": [
            "D1 08:00 起连续 7 天。每天开机 16 小时，1 台全期停用，其他每台在 D2–D6 中随机安排一次 120 分钟维护。",
            "原单在五种 2–6 步工艺中等概率抽取，批量 4–10 件。每道整批加工分钟为 20 加件数乘 10、15 或 20。",
            "同类工单共用毛坯库存。扣除预留与待检后约半数现货，余量 D1、D2 分批到货，按原单顺序预留。",
            "按机床类别、精度及已装夹具限制候选机位。每个合格机位配一套刀具或夹具，校验并发占用和程序版本。",
            "30 单交期为 D2–D5，100 单交期为 D3–D6，每日 16:00、20:00 或次日 00:00。均为软交期。",
            "另在 D2 10:00 追加急件，专用料 30、60 或 90 分钟后齐套，需精车、精铣，期望 18:00 完工。",
        ],
        "interpretation": {
            "truncated": "按现有机床和队列枚举顺序只检查前缀。达到上限时可行解仍需校验，不能推断全局最优。",
            "status": "unknown 为启发式派工未定或插单截断后未找到方案。infeasible 为全量下界已不可行或局部邻域无解。skipped 为基线不可用。",
            "failure_rate": "未形成通过校验的计划次数除以实际求解次数，不计因基线失败而跳过的求解。截断但已通过校验的计划不计失败。",
            "valid": "独立复核，软交期延误计警告。仅通过复核的计划发布业务指标。相同方案仍计入各策略统计。",
            "mean_valid": "各策略仅在自身有效样本上等权平均。原单与新增急件分别统计，业务时间单位为分钟。",
            "change_rate": "变更工序数除以原工序总数，分母包含冻结工序。原单总延期含插单前已存在的延期。",
            "utilization": "加工分钟除以七天窗口内可用机时，扣停机与维护，换型占机但不计加工。",
            "solve_ms": "本机单次求解毫秒，统计所有实际求解，不含输入生成和校验。comparison_ms 含全量及三策略复核。",
        },
        "groups": groups,
    }


if __name__ == "__main__":
    print(json.dumps(experiment(), ensure_ascii=False, indent=2, allow_nan=False))
