"""Build the self-contained offline workbench from validated local runs."""

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from validation import compare  # noqa: E402


def read_record(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    case = data["case"]
    if (data["mode"] not in ("replayed_inputs", "local_http_mcp", "ist_live")
            or data["status"] != "awaiting_choice"
            or not data["evaluation"]["nondominated"]):
        raise ValueError(f"{path.name} 需要 demo.py 产生的待选择结果")
    verified = compare(case, data["baseline"], data["candidates"], case["event"])
    if (not verified["baseline"]["valid"] or verified != data["evaluation"]
            or data["baseline_report"] != verified["baseline"]):
        raise ValueError(f"{path.name} 校验结果已变化，请重新运行")
    return {"file": path.name, "data": data}


def build(paths, destination=HERE / "index.html"):
    records = [read_record(p) for p in paths]
    if not records:
        raise ValueError("至少需要一份候选记录")
    payload = json.dumps(records, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    payload = payload.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    page = (HERE / "template.html").read_text(encoding="utf-8")
    script = "\n".join((HERE / name).read_text(encoding="utf-8")
                       for name in ("workbench.js", "live.js"))
    page = page.replace("__SCRIPT__", script).replace("__RECORDS__", payload)
    destination.write_text(page, encoding="utf-8")
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("paths", nargs="*", type=Path)
    ns = parser.parse_args()
    default = [ROOT / "outputs" / name for name in ("teacher.json", "conflict.json")]
    for name in ("health-early", "health-warning", "health-late", "notice"):
        record = ROOT / "outputs" / (name + ".json")
        if record.exists():
            default.append(record)
    print(build(ns.paths or default))
