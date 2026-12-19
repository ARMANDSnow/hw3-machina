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


def default_records():
    # Only the checked-in, separately verified archives can supply an IST history.
    # Explicit input files, even those marked ist_live, are plain schedule records.
    from web.replay import archives
    fixed = archives(ROOT / "outputs/live")
    health = [read_record(ROOT / "outputs" / (name + ".json"))
              for name in ("health-early", "health-warning", "health-late")]
    return [fixed["teacher"], fixed["conflict"], *health, fixed["notice"], fixed["combined"]]


def rulebook():
    blocks = (ROOT / "knowledge/rules.txt").read_text(encoding="utf-8").strip().split("\n\n")
    rules = {}
    for section in blocks[1:]:
        heading, body = section.split("\n", 1)
        number, name, version = heading.split()
        if number in rules or version != "v1.0" or not body.strip():
            raise ValueError("规则缺失、重复或版本不一致")
        rules[number] = {"title": f"{number} · {name} · {version}", "body": body}
    if list(rules) != [f"MX-{i:02d}" for i in range(1, 9)]:
        raise ValueError("规则集不完整")
    return rules


def embedded(data):
    value = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return value.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")


def build(paths=None, destination=HERE / "index.html"):
    records = default_records() if paths is None else [read_record(p) for p in paths]
    if not records:
        raise ValueError("至少需要一份候选记录")
    page = (HERE / "template.html").read_text(encoding="utf-8")
    script = "\n".join((HERE / name).read_text(encoding="utf-8")
                       for name in ("workbench.js", "live.js"))
    page = page.replace("__SCRIPT__", script).replace("__RULES__", embedded(rulebook()))
    page = page.replace("__RECORDS__", embedded(records))
    destination.write_text(page, encoding="utf-8")
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("paths", nargs="*", type=Path)
    ns = parser.parse_args()
    print(build(ns.paths or None))
