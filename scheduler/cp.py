"""可选 OR-Tools 对照实验。在小算例上用相邻弧准确建模换型。"""

from time import monotonic

from .engine import _eligible, _index, _result


def _sequence(model, tasks, candidates, starts, ends, prep, setup):
    """按机床建唯一回路，0 是虚拟首尾节点，未选该机床的工序走自环。"""
    if not candidates:
        return
    nodes = list(enumerate(candidates, 1))
    empty = model.new_bool_var("unused")
    arcs = [(0, 0, empty)]
    model.add(sum(candidates.values()) == 0).only_enforce_if(empty)
    for i, a in nodes:
        first = model.new_bool_var("first")
        arcs.extend([(0, i, first), (i, 0, model.new_bool_var("last")),
                     (i, i, candidates[a].Not())])
        model.add(prep[a] == starts[a]).only_enforce_if(first)
        for j, b in nodes:
            if i == j:
                continue
            follows = model.new_bool_var("adjacent")
            arcs.append((i, j, follows))
            change = setup if tasks[a][0]["order_id"] != tasks[b][0]["order_id"] else 0
            model.add(prep[b] >= ends[a]).only_enforce_if(follows)
            model.add(starts[b] == prep[b] + change).only_enforce_if(follows)
    model.add_circuit(arcs)


def solve_cp(case, baseline=None, event=None, strategy="urgent", timeout=10):
    """全量优化或冻结已开工任务后的全局重排。分级求解，共享总求解预算。"""
    from ortools.sat.python import cp_model

    if (event is None) != (baseline is None):
        raise ValueError("全局重排需要同时提供基线和事件")
    if strategy not in ("urgent", "protect", "stable") or timeout <= 0:
        raise ValueError("求解策略或超时参数无效")
    original = case["orders"]
    orders = original + ([event["order"]] if event else [])
    tasks = _index(orders)
    old = {r["op_id"]: r for r in baseline["operations"]} if baseline else {}
    if baseline and (baseline["status"] != "feasible" or old.keys() != _index(original).keys()
                     or len(old) != len(baseline["operations"]) or not 0 <= event["at"] < case["horizon"]):
        raise ValueError("基线或事件信息无效")
    frozen = {k for k, r in old.items() if r["setup_start"] <= event["at"]}
    label = "global_" + strategy if event else "cp_full"
    horizon = case["horizon"]
    model = cp_model.CpModel()
    integer = lambda name: model.new_int_var(0, horizon, name)
    starts, ends, prep = {}, {}, {}
    assigned = {m["machine_id"]: {} for m in case["machines"]}
    changed, moves = [], []
    ranks = []
    for k, (order, op, prev) in tasks.items():
        starts[k], ends[k], prep[k] = integer("start"), integer("end"), integer("setup")
        model.add(ends[k] == starts[k] + op["duration"])
        model.add(starts[k] >= order["release"])
        if prev:
            model.add(starts[k] >= ends[prev])
        if k in frozen:
            model.add(starts[k] == old[k]["start"])
            model.add(prep[k] == old[k]["setup_start"])
        elif event:
            model.add(prep[k] >= event["at"])
        choices = {}
        for i, machine in enumerate(case["machines"]):
            mid = machine["machine_id"]
            if not _eligible(machine, op) or (k in frozen and old[k]["machine_id"] != mid):
                continue
            selected = model.new_bool_var("assigned")
            choices[mid] = assigned[mid][k] = selected
            ranks.append((len(tasks)-len(starts)+1) * i * selected)
            slots = []
            for a, b in machine["windows"]:
                active = model.new_bool_var("window")
                slots.append(active)
                model.add(prep[k] >= a).only_enforce_if(active)
                model.add(ends[k] <= b).only_enforce_if(active)
            model.add(sum(slots) == selected)
        model.add(sum(choices.values()) == 1)
        if k in old and k not in frozen:
            move = integer("offset")
            model.add_abs_equality(move, starts[k]-old[k]["start"])
            moves.append(move)
            diff = model.new_bool_var("changed")
            same_machine = choices.get(old[k]["machine_id"], 0)
            # 偏移量 > 0 或更换机床，且仅在这两种情况下算变更。
            model.add(move + 1 - same_machine >= 1).only_enforce_if(diff)
            model.add(move + 1 - same_machine == 0).only_enforce_if(diff.Not())
            changed.append(diff)
    for candidates in assigned.values():
        _sequence(model, tasks, candidates, starts, ends, prep, case["setup"])

    late, delays = [], []
    for order in orders:
        finish = ends[order["operations"][-1]["op_id"]]
        delay = integer("delay")
        model.add_max_equality(delay, [finish-order["due"], 0])
        if order.get("hard_due"):
            model.add(delay == 0)
        if event and order["order_id"] == event["order"]["order_id"]:
            urgent_cost = [("urgent_delay", delay)]
        else:
            flag = model.new_bool_var("late")
            model.add(delay > 0).only_enforce_if(flag)
            model.add(delay == 0).only_enforce_if(flag.Not())
            late.append(flag)
            delays.append(delay)

    original_cost = [("late_count", sum(late)), ("original_delay", sum(delays))]
    movement = [("changed", sum(changed)), ("moved_minutes", sum(moves))]
    goals = original_cost
    if event:
        goals = {
            "urgent": urgent_cost + original_cost + movement,
            "protect": original_cost + urgent_cost + movement,
            "stable": movement + original_cost + urgent_cost,
        }[strategy]
        goals += [("urgent_end", ends[event["order"]["operations"][-1]["op_id"]])]
    span = integer("makespan")
    model.add_max_equality(span, list(ends.values()))
    goals += [("makespan", span), ("sum_starts", sum(starts.values())),
              ("machine_preference", sum(ranks))]

    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    deadline = monotonic() + timeout
    stages = []
    incumbent = None
    for name, objective in goals:
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        model.minimize(objective)
        solver.parameters.max_time_in_seconds = remaining
        status = solver.solve(model)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            if status == cp_model.INFEASIBLE and incumbent is None:
                return _result(label, [], frozen, reason="约束求解证明当前模型不可行")
            if status == cp_model.MODEL_INVALID:
                raise ValueError(model.validate())
            break
        value = solver.value(objective)
        stages.append(dict(goal=name, value=value, bound=solver.best_objective_bound,
                           optimal=status == cp_model.OPTIMAL))
        rows = [
            dict(op_id=k, order_id=tasks[k][0]["order_id"], machine_id=mid,
                 start=solver.value(starts[k]), end=solver.value(ends[k]),
                 setup_start=solver.value(prep[k]))
            for mid, choices in assigned.items() for k, active in choices.items()
            if solver.value(active)
        ]
        changes = [r["op_id"] for r in rows if r["op_id"] in old and
                   any(r[f] != old[r["op_id"]][f] for f in ("machine_id", "start", "end"))]
        incumbent = _result(label, rows, frozen, changes, set(old)-frozen)
        if status != cp_model.OPTIMAL:
            break
        model.add(objective == value)
    if incumbent is None:
        incumbent = _result(label, [], frozen, reason="预算内未找到可行解，可增加时间后重试")
        incumbent["status"] = "unknown"
    incumbent.update(stages=stages, optimal=len(stages) == len(goals) and stages[-1]["optimal"])
    return incumbent
