"""可在无第三方依赖的 Python 环境运行的派工与局部插单工具。"""

from collections import deque
from itertools import islice


def _index(orders):
    if len({o["order_id"] for o in orders}) != len(orders):
        raise ValueError("工单号重复")
    tasks = {}
    for order in orders:
        prev = None
        for op in order["operations"]:
            oid = op["op_id"]
            if oid in tasks or op["duration"] <= 0:
                raise ValueError("工序号重复或工时无效：" + oid)
            tasks[oid] = order, op, prev
            prev = oid
        if prev is None:
            raise ValueError("工单缺少工序：" + order["order_id"])
    return tasks


def _eligible(machine, op):
    return (machine["available"] and machine["machine_id"] in op["machines"]
            and machine["grade"] >= op["grade"])


def _slot(case, machine, task, pred, tail, at=0, earliest=0):
    """将换型与加工连续放入同一可用窗口。换型可与前道加工并行。"""
    order, op, _ = task
    change = case["setup"] if tail and tail["order_id"] != order["order_id"] else 0
    ready = max(order["release"], pred["end"] if pred else 0, earliest)
    free = max(at, tail["end"] if tail else 0)
    for lo, hi in sorted(machine["windows"]):
        start = max(ready, max(free, lo) + change)
        end = start + op["duration"]
        if end <= min(hi, case["horizon"]):
            return dict(op_id=op["op_id"], order_id=order["order_id"],
                        machine_id=machine["machine_id"], setup_start=start-change,
                        start=start, end=end)
    return None


def _result(strategy, rows, frozen=(), changed=(), scope=(), reason=""):
    return dict(status="infeasible" if reason else "feasible", strategy=strategy,
                operations=sorted(rows, key=lambda r: (r["start"], r["machine_id"])),
                frozen=sorted(frozen), changed=sorted(changed), scope=sorted(scope),
                reason=reason)


def _on_time(orders, rows):
    return all(not order.get("hard_due") or
               rows[order["operations"][-1]["op_id"]]["end"] <= order["due"]
               for order in orders)


def _dispatch_failure(case, reason):
    """忽略其他工单的资源竞争和换型，逐单计算最早完工下界。"""
    for order in case["orders"]:
        pred = None
        for op in order["operations"]:
            choices = [_slot(case, m, (order, op, None), pred, None)
                       for m in case["machines"] if _eligible(m, op)]
            slots = [row for row in choices if row]
            if not slots:
                return _result("full", [], reason="即使独占机床也无可用时间窗：" + op["op_id"])
            pred = min(slots, key=lambda row: row["end"])
        if order.get("hard_due") and pred["end"] > order["due"]:
            return _result("full", [], reason="最早完工下界已超过硬交期：" + order["order_id"])
    # 贪心选择可能挡住其他工单，不能由此推断所有分配均无解。
    result = _result("full", [], reason=reason + "，请尝试约束求解")
    result["status"] = "unknown"
    return result


def solve_full(case):
    """按最早可开工、交期、完工时间依次派工。仅接收已通过开工检查的工单。"""
    pending = _index(case["orders"])
    done, tails = {}, {}
    while pending:
        choices = []
        for oid, task in pending.items():
            order, op, prev = task
            if prev and prev not in done:
                continue
            for m in case["machines"]:
                if not _eligible(m, op):
                    continue
                row = _slot(case, m, task, done.get(prev), tails.get(m["machine_id"]))
                if row:
                    rank = (row["start"], order["due"], row["end"], oid, m["machine_id"])
                    choices.append((rank, row))
        if not choices:
            return _dispatch_failure(case, "当前派工顺序下无可用时间窗：" + ", ".join(pending))
        _, row = min(choices, key=lambda item: item[0])
        done[row["op_id"]] = tails[row["machine_id"]] = row
        pending.pop(row["op_id"])
    if not _on_time(case["orders"], done):
        return _dispatch_failure(case, "当前派工顺序未满足硬交期")
    return _result("full", done.values())


def _insertions(queues, machines, steps, frozen, i=0):
    """只给新工序选机和插入点，保留旧机床队列的相对顺序。"""
    if i == len(steps):
        yield queues
        return
    op = steps[i]
    for machine in machines:
        if not _eligible(machine, op):
            continue
        mid = machine["machine_id"]
        line = queues[mid]
        for pos in range(len(line)+1):
            if pos < len(line) and line[pos] in frozen:
                continue
            updated = dict(queues)
            updated[mid] = line[:pos] + [op["op_id"]] + line[pos:]
            yield from _insertions(updated, machines, steps, frozen, i+1)


def _propagate(case, tasks, queues, old, frozen, at):
    """按工艺和机床先后关系向后传播延误，遇到互相等待的队列就丢弃。"""
    machines = {m["machine_id"]: m for m in case["machines"]}
    dependencies, next_ops, location = {}, {}, {}
    for mid, line in queues.items():
        tail = None
        for oid in line:
            location[oid] = mid, tail
            deps = {p for p in (tail, tasks[oid][2]) if p}
            dependencies[oid] = deps
            for parent in sorted(deps):
                next_ops.setdefault(parent, []).append(oid)
            tail = oid

    # 插入点之前的加工和不依赖新工序的独立分支禁止调整。
    affected = set(tasks) - set(old)
    stack = list(affected)
    while stack:
        for child in next_ops.get(stack.pop(), []):
            if child not in affected:
                affected.add(child)
                stack.append(child)
    scope = (affected & set(old)) - frozen
    ready = deque(oid for oid, deps in dependencies.items() if not deps)
    done = {}
    while ready:
        oid = ready.popleft()
        mid, tail = location[oid]
        task = tasks[oid]
        if not _eligible(machines[mid], task[1]):
            return None
        # 旧工序不主动提前。只有真正受前序、换型或时间窗影响的工序才会移动。
        row = _slot(case, machines[mid], task, done.get(task[2]), done.get(tail),
                    0 if oid in frozen else at, old[oid]["start"] if oid in old else 0)
        if not row or (oid in old and oid not in scope and any(row[k] != old[oid][k] for k in row)):
            return None
        done[oid] = row
        for child in next_ops.get(oid, []):
            dependencies[child].remove(oid)
            if not dependencies[child]:
                ready.append(child)
    return (done, scope) if len(done) == len(tasks) else None


def _costs(orders, urgent, old, done, changed):
    def finish(order):
        return done[order["operations"][-1]["op_id"]]["end"]

    late = [max(0, finish(order)-order["due"]) for order in orders]
    urgent_late = max(0, finish(urgent)-urgent["due"])
    original = (sum(t > 0 for t in late), sum(late))
    movement = (len(changed), sum(abs(done[k]["start"]-old[k]["start"]) for k in changed))
    common = (finish(urgent), max(r["end"] for r in done.values()))
    return {
        "urgent": (urgent_late, original, movement, common),
        "protect": (original, urgent_late, movement, common),
        "stable": (movement, original, urgent_late, common),
    }


def replan(case, baseline, event, strategy, limit=10000):
    """枚举有限局部邻域。保护承诺/急件优先均先服从明确的硬截止。"""
    if strategy not in ("urgent", "protect", "stable") or limit < 1:
        raise ValueError("未知策略或搜索上限无效")
    if baseline["status"] != "feasible":
        raise ValueError("需要可行基线")
    at, new = event["at"], event["order"]
    if not 0 <= at < case["horizon"] or new["order_id"] in {o["order_id"] for o in case["orders"]}:
        raise ValueError("事件时间超出计划期或工单已存在")
    orders = case["orders"] + [new]
    old = {r["op_id"]: r for r in baseline["operations"]}
    if len(old) != len(baseline["operations"]) or old.keys() != _index(case["orders"]).keys():
        raise ValueError("基线工序与原始工单不匹配")
    tasks = _index(orders)
    frozen = {k for k, r in old.items() if r["setup_start"] <= at}
    queues = {m["machine_id"]: [] for m in case["machines"]}
    for row in sorted(old.values(), key=lambda r: r["start"]):
        queues[row["machine_id"]].append(row["op_id"])

    best, best_cost, examined = None, None, 0
    candidates = _insertions(queues, case["machines"], new["operations"], frozen)
    for placement in islice(candidates, limit):
        examined += 1
        candidate = _propagate(case, tasks, placement, old, frozen, at)
        if not candidate:
            continue
        done, scope = candidate
        if not _on_time(orders, done):
            continue
        changed = {k for k in old if any(old[k][f] != done[k][f]
                                        for f in ("machine_id", "start", "end"))}
        cost = _costs(case["orders"], new, old, done, changed)[strategy]
        if best_cost is None or cost < best_cost:
            best_cost = cost
            best = _result(strategy, done.values(), frozen, changed, scope)

    truncated = examined == limit and next(candidates, None) is not None
    if not best:
        why = "达到搜索上限，未找到可行插入点" if truncated else "当前局部邻域内没有满足窗口及硬交期的插入点"
        best = _result(strategy, [], frozen, reason=why)
        if truncated:
            best["status"] = "unknown"
    best.update(examined=examined, truncated=truncated)
    return best
