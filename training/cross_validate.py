"""固定轮数和阈值，轮流留出完整轴承。每个轴承恰好测试一次。"""
from pathlib import Path
import argparse
import json
from statistics import mean


def folds(names):
    ordered = sorted(names)
    if len(ordered) < 3 or len(set(ordered)) != len(ordered):
        raise ValueError("至少需要 3 个不同的轴承")
    for i, target in enumerate(ordered):
        val = ordered[(i + 1) % len(ordered)]
        yield {"train": [b for b in ordered if b not in (target, val)],
               "validation": [val], "test": [target]}


def run_all(cache, dest, device):
    from .prepare import SPLIT
    from .train import run
    rows = {}
    for split in folds(sum(SPLIT.values(), [])):
        name = split["test"][0]
        folder = dest / name
        run(device, 24, folder, cache, seed=101, split=split)
        scores = json.loads((folder / "metrics.json").read_text())
        rows[name] = {"validation": split["validation"][0], "epoch": scores["teacher_epoch"],
                      "scores": {k: scores["models"][k]["test"] for k in ("cnn", "baseline", "student")}}
    average = {model: {metric: mean(r["scores"][model][metric] for r in rows.values())
                       for metric in ("macro_f1", "late_recall", "auc")}
               for model in ("cnn", "baseline", "student")}
    summary = {"device": device, "seed": 101, "source": scores["source"]["sha256"],
               "per_bearing": rows, "equal_bearing_average": average}
    (dest / "cross-validation.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(average)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", choices=("cpu","cuda"), default="cpu")
    parser.add_argument("--cache", type=Path, default=Path("data/cache/xjtu.npz"))
    parser.add_argument("--dest", type=Path, default=Path("data/cache/rotation"))
    run_all(**vars(parser.parse_args()))
