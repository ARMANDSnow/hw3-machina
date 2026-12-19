"""列出三个模型基于相同整轴承留出集的对照结果，导出蒸馏学生。"""
import argparse
import json
from pathlib import Path

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F
from sklearn.metrics import confusion_matrix, f1_score, recall_score, roc_auc_score

from .inference import predict_risk
from .prepare import NAMES, SPLIT


class VibrationCNN(nn.Module):
    """对每段连续的振动波形独立卷积，再汇总为每条记录一个分数。"""
    def __init__(self):
        super().__init__()
        self.encoder = nn.Sequential(
            nn.Conv1d(2, 12, 17, stride=8), nn.ReLU(),
            nn.Conv1d(12, 16, 9, stride=4), nn.ReLU(),
            nn.Conv1d(16, 16, 5, stride=2), nn.ReLU(),
        )
        self.head = nn.Sequential(nn.Linear(32, 16), nn.ReLU(), nn.Linear(16, 1))

    def forward(self, x):
        y = self.encoder(x.flatten(0, 1))
        summary = torch.cat([y.mean(dim=2), y.amax(dim=2)], dim=1)
        return self.head(summary.view(len(x), x.shape[1], -1).mean(dim=1)).flatten()


def assess(y, score):
    pred = score >= 0.5
    return {"n": len(y), "confusion": confusion_matrix(y, pred, labels=[0, 1]).tolist(),
            "macro_f1": float(f1_score(y, pred, average="macro", zero_division=0)),
            "late_recall": float(recall_score(y, pred, zero_division=0)),
            "auc": float(roc_auc_score(y, score))}


def run(device, epochs, dest, cache, seed=101, split=None):
    split = SPLIT if split is None else split
    torch.manual_seed(seed)
    torch.set_num_threads(4)
    dest.mkdir(exist_ok=True, parents=True)
    data = np.load(cache, allow_pickle=False)
    bearing, record, late = data["bearing"], data["record"], data["late"]
    train, val, test = [np.isin(bearing, split[k]) for k in ("train", "validation", "test")]
    assert ((train.astype(int) + val + test) == 1).all()
    feats = data["features"]
    log_features = np.log1p(feats)
    mean = log_features[train].mean(axis=0)
    scale = np.maximum(log_features[train].std(axis=0), 1e-9)
    x = torch.tensor((log_features - mean) / scale, dtype=torch.float32, device=device)
    y = torch.tensor(late, dtype=torch.float32, device=device)
    idx = torch.tensor(np.flatnonzero(train), device=device)
    val_idx = torch.tensor(np.flatnonzero(val), device=device)
    weight = (1 - y[idx].mean()) / y[idx].mean()
    report = {"split": split, "source": json.loads(str(data["source"])), "seed": seed,
              "device": device, "torch": str(torch.__version__), "epochs": epochs, "models": {}}

    # 先按轴承分组，训练阶段只用训练记录；验证集决定教师停止轮次。
    net = VibrationCNN().to(device)
    waves = torch.tensor(data["signals"], device=device)
    waves -= waves.mean(dim=-1, keepdim=True)
    waves = torch.asinh(waves)  # 平滑极端脉冲，保留机器之间的幅度变化
    opt = torch.optim.AdamW(net.parameters(), lr=.002)
    best = None
    for epoch in range(1, epochs + 1):
        for batch in idx[torch.randperm(len(idx), device=device)].split(32):
            loss = F.binary_cross_entropy_with_logits(net(waves[batch]), y[batch], pos_weight=weight)
            opt.zero_grad()
            loss.backward()
            opt.step()
        with torch.no_grad():
            logits = net(waves[val_idx])
            vloss = F.binary_cross_entropy_with_logits(logits, y[val_idx], pos_weight=weight).item()
        if best is None or vloss < best[0]:
            best = vloss, epoch, {k: v.clone() for k, v in net.state_dict().items()}
    net.load_state_dict(best[2])
    net.eval()
    report["teacher_epoch"] = best[1]
    with torch.no_grad():
        teacher = torch.cat([net(block) for block in waves.split(32)])
    scores = {"cnn": teacher.sigmoid().cpu().numpy()}

    # 完全相同的线性结构、初始化和优化器。学生另学习教师在训练集上的软标签。
    for name in ("baseline", "double_weight", "student"):
        linear = nn.Linear(len(NAMES), 1).to(device)
        nn.init.zeros_(linear.weight)
        nn.init.zeros_(linear.bias)
        opt = torch.optim.LBFGS(linear.parameters(), max_iter=100, line_search_fn="strong_wolfe")
        soft = teacher[idx].sigmoid()
        weights = 1 + (weight - 1) * y[idx]
        def objective():
            opt.zero_grad()
            logits = linear(x[idx]).flatten()
            loss = F.binary_cross_entropy_with_logits(logits, y[idx], weight=weights)
            if name != "baseline":
                # 教师已用类别权重训练。保留对软标签再次加权的初版作消融比较。
                extra = weights if name == "double_weight" else None
                imitation = F.binary_cross_entropy_with_logits(logits, soft, weight=extra)
                loss = .5 * (loss + imitation)
            loss = loss + .002 * linear.weight.square().sum()
            loss.backward()
            return loss
        opt.step(objective)
        with torch.no_grad():
            scores[name] = linear(x).sigmoid().flatten().cpu().numpy()
        print(name, "trained", flush=True)
    model = {"model_id": "xjtu-stage-student-v1", "names": NAMES, "threshold": 0.5,
             "mean": mean.tolist(), "scale": scale.tolist(),
             "weights": linear.weight.detach().cpu().flatten().tolist(), "bias": linear.bias.item()}
    for name, pred in scores.items():
        report["models"][name] = {"validation": assess(late[val], pred[val]),
                                  "test": assess(late[test], pred[test]),
                                  "per_bearing": {b: assess(late[bearing == b], pred[bearing == b])
                                                  for b in split["test"]}}
    exported = np.array([predict_risk(row, model)["risk"] for row in feats])
    report["max_export_error"] = float(np.max(np.abs(exported - scores["student"])))
    assert report["max_export_error"] < 1e-5
    sample = np.flatnonzero(bearing == split["test"][0])
    examples = {}
    for key, i in [("early", sample[0]), ("late", sample[-1])]:
        examples[key] = {"bearing": str(bearing[i]), "record": int(record[i]),
                         "features": feats[i].tolist(), **predict_risk(feats[i], model)}
    for name, obj in [("model", model), ("examples", examples), ("metrics", report)]:
        (dest / (name + ".json")).write_text(json.dumps(obj, ensure_ascii=False, indent=2,
                                                        allow_nan=False) + "\n", encoding="utf-8")
    for k, v in report["models"].items():
        print(k, v["test"])
    print("示例", {k: v["risk"] for k, v in examples.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    parser.add_argument("--epochs", type=int, default=24)
    parser.add_argument("--dest", type=Path, default=Path("training"))
    parser.add_argument("--cache", type=Path, default=Path("data/cache/xjtu.npz"))
    args = parser.parse_args()
    run(**vars(args))
