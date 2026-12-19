"""从已测试的项目源码构建可粘贴到 IST 的无第三方依赖单文件，不复制密钥。"""
from pathlib import Path
import json
import ast

ROOT = Path(__file__).resolve().parent.parent


def single(files):
    sources = []
    for path in files:
        src = (ROOT / path).read_text()
        lines = src.splitlines()
        # 本地模块按依赖顺序拼入，保留标准库。
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.ImportFrom) and node.module.split(".")[0] in {
                    "scheduler", "validation", "knowledge", "workflow", "training", "ist"}:
                for index in range(node.lineno-1, node.end_lineno):
                    lines[index] = ""
        sources.append("\n".join(lines))
    return "\n\n".join(sources) + "\n"


def build(out):
    out.mkdir(parents=True,exist_ok=True)
    planner = single(["scheduler/sample.py", "scheduler/engine.py", "validation/audit.py",
                      "knowledge/__init__.py", "workflow.py", "ist/receipt.py", "ist/planner.py"])
    (out/"machina_plan.py").write_text(planner)
    model = json.loads((ROOT/"training/model.json").read_text())
    examples = json.loads((ROOT/"training/examples.json").read_text())
    feat = {k: examples[k]["features"] for k in ("early", "late")}
    source = single(["training/inference.py"])
    source = source[:source.index("    if model is None:")] + source[source.index("    if not len(features)"):]
    source += f"\nMODEL = {model!r}\nEXAMPLES = {feat!r}\n"
    source += '''
def main(signal: str):
    """early、late 对应留出轴承两次记录。也可传 8 项特征的 JSON 数组。"""
    import json
    values = EXAMPLES[signal] if signal in EXAMPLES else json.loads(signal)
    return predict_risk(values, MODEL)
'''
    (out/"machina_risk.py").write_text(source)
    for path in out.glob("machina_*.py"):
        compile(path.read_text(), str(path), "exec")


if __name__ == "__main__":
    build(ROOT / "outputs" / "ist")
