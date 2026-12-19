"""Independent, static FJSP comparison. Run from hw3 with python -m experiments.fjsp.

Optional --source-dir points to a checkout of the pinned SchedulingLab revision.
Only aggregate metrics are printed. No external instances or plans are saved.
"""
import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import platform
from time import perf_counter
from typing import NamedTuple

import httpx
import ortools
from ortools.sat.python import cp_model


REVISION = "ac4c3402312bfbeafcf4472d78be567d4e6b46ab"
REPO = "https://github.com/SchedulingLab/fjsp-instances"
RAW = "https://raw.githubusercontent.com/SchedulingLab/fjsp-instances/" + REVISION
CHECKSUMS = {
    "instances.json": "0943429dcae036607067b11ae2e0eb4f0960c7dd6c9ef572e23eb2fa96325c1a",
    "brandimarte/mk01.txt": "449ada8093e03a84bf2255fa2a1673ccbc80cce7b82e855c5216533a330751ff",
    "brandimarte/mk03.txt": "0eb4b563ac5d635c0229769184ab8959f24cc78c725a1277a1e6a2d7bc7f4228",
}
SEED = 2026
SECONDS = 45


@dataclass(frozen=True)
class Instance:
    machines: int
    # jobs[j][k] maps each eligible machine to its own processing time.
    jobs: tuple[tuple[dict[int, int], ...], ...]


class Step(NamedTuple):
    job: int
    operation: int
    machine: int
    start: int
    end: int


def parse(text: str) -> Instance:
    """SchedulingLab format. Each nonempty line after the header describes one job."""
    lines = [line.split() for line in text.splitlines() if line.strip()]
    if not lines or len(lines[0]) != 2:
        raise ValueError("expected job and machine counts")
    n, machines = map(int, lines[0])
    if n <= 0 or machines <= 0 or n != len(lines) - 1:
        raise ValueError("invalid dimensions")
    jobs = []
    for line in lines[1:]:
        values = iter(map(int, line))
        count = next(values)
        if count <= 0:
            raise ValueError("empty job")
        operations = []
        for _ in range(count):
            size = next(values, 0)
            if not 1 <= size <= machines:
                raise ValueError("invalid alternative count")
            alternatives = {}
            for _ in range(size):
                machine, duration = next(values, -1), next(values, 0)
                if machine in alternatives or not 0 <= machine < machines or duration <= 0:
                    raise ValueError("missing, duplicate or invalid machine and duration")
                alternatives[machine] = duration
            operations.append(alternatives)
        if next(values, None) is not None:
            raise ValueError("unused fields")
        jobs.append(tuple(operations))
    return Instance(machines, tuple(jobs))


def dispatch(instance):
    """Append one available operation at a time. No due dates, setups or calendar."""
    heads = [0] * len(instance.jobs)
    ready = [0] * len(instance.jobs)
    free = [0] * instance.machines
    plan = []
    for _ in range(sum(map(len, instance.jobs))):
        options = []
        for j, job in enumerate(instance.jobs):
            k = heads[j]
            if k < len(job):
                for m, duration in job[k].items():
                    start = max(ready[j], free[m])
                    options.append((start, start + duration, j, k, m))
        start, end, j, k, m = min(options)
        plan.append(Step(j, k, m, start, end))
        heads[j] += 1
        ready[j] = free[m] = end
    return plan


def solve(instance):
    """Optional intervals share start/end, with exactly one machine-specific duration."""
    model = cp_model.CpModel()
    horizon = sum(max(op.values()) for job in instance.jobs for op in job)
    slots = [[] for _ in range(instance.machines)]
    variables, final = [], []
    for j, job in enumerate(instance.jobs):
        previous = 0
        for k, alternatives in enumerate(job):
            start = model.new_int_var(0, horizon, "start")
            end = model.new_int_var(0, horizon, "end")
            model.add(start >= previous)
            choices = {}
            for m, duration in alternatives.items():
                selected = model.new_bool_var("selected")
                slots[m].append(model.new_optional_interval_var(start, duration, end, selected, "slot"))
                choices[m] = selected
            model.add_exactly_one(choices.values())
            variables.append((j, k, start, end, choices))
            previous = end
        final.append(previous)
    for intervals in slots:
        model.add_no_overlap(intervals)
    span = model.new_int_var(0, horizon, "makespan")
    model.add_max_equality(span, final)
    model.minimize(span)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = SEED
    solver.parameters.max_time_in_seconds = SECONDS
    status = solver.solve(model)
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        raise RuntimeError("no incumbent: " + solver.status_name(status))
    plan = []
    for j, k, start, end, choices in variables:
        machine, = [m for m, selected in choices.items() if solver.boolean_value(selected)]
        plan.append(Step(j, k, machine, solver.value(start), solver.value(end)))
    return plan, {
        "status": solver.status_name(status),
        "objective": solver.value(span),
        "lower_bound": solver.best_objective_bound,
        "branches": solver.num_branches,
        "conflicts": solver.num_conflicts,
        "deterministic_time": round(solver.response_proto.deterministic_time, 6),
    }


def validate(instance, plan):
    """Rebuild every job and machine timeline independently from the returned rows."""
    ends = {}
    busy = [[] for _ in range(instance.machines)]
    for step in plan:
        if not isinstance(step, Step) or any(type(v) is not int for v in step):
            raise ValueError("expected integer schedule row")
        j, k, m, start, end = step
        if not (0 <= j < len(instance.jobs) and 0 <= k < len(instance.jobs[j])):
            raise ValueError("unknown operation")
        if (j, k) in ends:
            raise ValueError("duplicated operation")
        if start < 0 or end <= start or instance.jobs[j][k].get(m) != end - start:
            raise ValueError("invalid processing interval or machine")
        ends[j, k] = (start, end)
        busy[m].append((start, end))
    for j, job in enumerate(instance.jobs):
        previous = 0
        for k in range(len(job)):
            if (j, k) not in ends or ends[j, k][0] < previous:
                raise ValueError("missing or out-of-order operation")
            previous = ends[j, k][1]
    for occupancy in busy:
        occupancy.sort()
        if any(left[1] > right[0] for left, right in zip(occupancy, occupancy[1:])):
            raise ValueError("machine overlap")
    span = max(end for _, end in ends.values())
    work = sum(end - start for start, end in ends.values())
    return {"valid": True, "makespan": span, "processing_time": work,
            "utilization": round(work / (instance.machines * span), 6)}


def _read(name, source_dir):
    expected = CHECKSUMS[name]
    if source_dir is None:
        response = httpx.get(f"{RAW}/{name}", follow_redirects=False, trust_env=False, timeout=15)
        response.raise_for_status()
        raw = response.content
    else:
        raw = (source_dir / name).read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError("source checksum mismatch: " + name)
    return raw.decode("utf-8")


def benchmark(instance, reference):
    operations = [op for job in instance.jobs for op in job]
    results = {
        "jobs": len(instance.jobs), "machines": instance.machines, "operations": len(operations),
        "alternatives": sum(map(len, operations)),
        "flexible_operations": sum(len(op) > 1 for op in operations),
        "machine_dependent_durations": sum(len(set(op.values())) > 1 for op in operations),
        "catalog_optimum": reference,
    }
    for name in ("dispatch", "cp_sat"):
        started = perf_counter()
        if name == "dispatch":
            plan, extra = dispatch(instance), {}
        else:
            plan, extra = solve(instance)
        elapsed = perf_counter() - started
        values = validate(instance, plan)
        span = values["makespan"]
        if name == "cp_sat":
            if extra.pop("objective") != span or extra["lower_bound"] > span:
                raise ValueError("CP objective disagrees with independent validation")
            extra["gap_to_bound"] = round((span - extra["lower_bound"]) / span, 6)
        results[name] = {**values, **extra, "elapsed_seconds": round(elapsed, 6),
                         "gap_to_catalog": round((span - reference) / reference, 6)}
    return results


def experiment(source_dir=None):
    catalog = json.loads(_read("instances.json", source_dir))
    cases = {}
    for name in ("mk01", "mk03"):
        item, = [row for row in catalog if row["name"] == name]
        path = item["path"]
        instance = parse(_read(path, source_dir))
        if (len(instance.jobs), instance.machines) != (item["jobs"], item["machines"]):
            raise ValueError("catalog dimensions disagree with data")
        cases[name] = {"path": path, **benchmark(instance, item["optimum"])}
    return {
        "scope": "独立静态 FJSP 对照，不能用于衡量 IST 排程或插单算法的性能。",
        "objective": "最小化最大完工时间 Cmax，单位沿用算例。所有工件零时刻可用，工序不可中断，"
                     "每道工序选择一台允许的机床并采用对应工时，工艺顺序固定，每台机床同时最多加工一道工序。",
        "excluded": ["交期", "换型", "停机日历", "库存", "插单", "计划扰动"],
        "dispatch": "按最早开工、最早完工、工件号、工序号、机床号依次排序，追加到机床队尾。",
        "cp_sat": "各候选机床使用可选区间，恰选一个。未输入目录参考值或贪心解。",
        "units": {"gap_to_catalog": "(Cmax - catalog_optimum) / catalog_optimum",
                  "gap_to_bound": "(Cmax - lower_bound) / Cmax",
                  "utilization": "processing_time / (machines * Cmax)",
                  "elapsed_seconds": "单次本机计时，包含建模和结果提取，不含下载、解析与独立校验。"},
        "source": {"revision": REVISION, "repository": f"{REPO}/tree/{REVISION}",
                   "catalog": f"{REPO}/blob/{REVISION}/instances.json",
                   "format": f"{REPO}/blob/{REVISION}/README.md", "data_root": RAW + "/",
                   "original_study": "https://doi.org/10.1007/BF02023073",
                   "reference": "仅作同版本目录 optimum 字段对照。最优性由本次 CP-SAT 状态与下界判断。",
                   "sha256": CHECKSUMS},
        "environment": {"python": platform.python_version(), "ortools": ortools.__version__,
                        "os": platform.system(), "machine": platform.machine(), "workers": 1,
                        "seed": SEED, "cp_time_limit_seconds_per_case": SECONDS},
        "cases": cases,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path)
    args = parser.parse_args()
    print(json.dumps(experiment(args.source_dir), indent=2, ensure_ascii=False, allow_nan=False))
