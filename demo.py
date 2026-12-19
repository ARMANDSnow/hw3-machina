"""本地脚本。在线模式连实际 HTTP/MCP，回放模式读已记录的输入。"""
import argparse
import json
import os
from pathlib import Path
from workflow import baseline_step, propose, adopt
from services.client import fetch_inputs

ROOT = Path(__file__).resolve().parent


def inputs(name, url=None):
    ids = ["WO104"] if name == "urgent" else ["WO101", "WO102", "WO103"]
    if url:
        return fetch_inputs(url, ids, os.getenv("MACHINA_TOOLS_TOKEN"))
    return json.loads((ROOT / "services/evidence" / f"{name}.json").read_text())


def run(case_id, url=None, notice=None, risk=None, optimize=False, confirmed=False):
    state = baseline_step(case_id, inputs("teacher", url), risk, notice, confirmed)
    data = propose(state, inputs("urgent", url))
    data["mode"] = "local_http_mcp" if url else "replayed_inputs"
    if optimize:
        from scheduler.cp import solve_cp
        from validation import validate
        case = data["case"]
        for kind, args in (("full_cp", ()), ("replan_cp", (data["baseline"], case["event"]))):
            plan = solve_cp(case, *args)
            data[kind] = dict(plan=plan, report=validate(case, plan, *args))
    return data


def read_risk(stage):
    from training.inference import predict_risk
    sample = json.loads((ROOT / "training/examples.json").read_text())[stage]
    return {"M3": {**predict_risk(sample["features"]), "bearing": sample["bearing"],
                   "record": sample["record"], "stage": stage}}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--case", choices=("teacher", "conflict", "health"), default="teacher")
    p.add_argument("--live", action="store_true", help="使用实际 API 和 MCP")
    p.add_argument("--url", default="http://127.0.0.1:8765")
    p.add_argument("--notice", type=Path)
    p.add_argument("--signal", choices=("early", "late"))
    p.add_argument("--confirmed", action="store_true", help="仿真复检确认 M3 精度不足")
    p.add_argument("--optimize", action="store_true")
    p.add_argument("--output", type=Path)
    p.add_argument("--choose", choices=("urgent", "stable", "protect"))
    p.add_argument("--from-result", type=Path)
    a = p.parse_args()
    if a.choose or a.from_result:
        if not (a.choose and a.from_result):
            p.error("先生成候选文件，再指定 --from-result 和 --choose")
        data = adopt(json.loads(a.from_result.read_text()), a.choose)
        print("已选择", a.choose, "原计划不变，新方案单独保存")
    else:
        data = run(a.case, a.url if a.live else None, a.notice.read_text() if a.notice else None,
                   read_risk(a.signal) if a.signal else None, a.optimize, a.confirmed)
        print(data["mode"], data["status"], "候选 / 急单延误 / 原单延误 / 变更道数 / 累计偏移 / 工期")
        for name in data["evaluation"]["nondominated"]:
            m = data["evaluation"]["reports"][name]["metrics"]
            print(name, *(m[k] for k in ("urgent_delay","original_delay","change_count","moved_minutes","makespan")))
        print(data["evaluation"]["omitted"])
    path = a.output or ROOT / "outputs" / (data.get("case_id") or a.case)
    if not a.output:
        path = path.with_suffix(".selected.json" if a.choose else ".json")
    if a.from_result and path.resolve() == a.from_result.resolve():
        p.error("不得覆盖原候选文件")
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    print(path)


if __name__ == "__main__":
    main()
