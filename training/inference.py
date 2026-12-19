"""无第三方依赖的 XJTU-SY 振动末段识别。接收八个物理统计量。"""


def features_from_axes(horizontal, vertical):
    """双通道各 32768 点，顺序与 prepare.summarize 一致。"""
    import math
    result = []
    for axis in (horizontal, vertical):
        if len(axis) != 32768 or not all(math.isfinite(v) for v in axis):
            raise ValueError("每个方向需要 32768 个有限振动采样值")
        center = math.fsum(axis) / len(axis)
        x = [v - center for v in axis]
        power = math.fsum(v*v for v in x) / len(x)
        if power <= 0:
            raise ValueError("通道无变化，需要复检")
        result.extend([math.sqrt(power), max(abs(v) for v in x),
                       math.fsum(v**4 for v in x) / len(x) / max(power**2, 1e-20),
                       math.sqrt(math.fsum((b-a)**2 for a, b in zip(x, x[1:])) / (len(x)-1))])
    return result


def predict_risk(features, model=None):
    import math
    if model is None:
        import json
        from pathlib import Path
        model = json.loads(Path(__file__).with_name("model.json").read_text(encoding="utf-8"))
    if not len(features) == len(model["names"]) == len(model["mean"]) == len(model["scale"]) == len(model["weights"]) == 8:
        raise ValueError("需要水平、垂直两通道各四个特征")
    if any(not math.isfinite(x) or x < 0 for x in features) or not (features[0] and features[4]):
        raise ValueError("振动统计量无效，需要复检")
    z = [(math.log1p(x) - mean) / scale
         for x, mean, scale in zip(features, model["mean"], model["scale"])]
    score = model["bias"] + sum(w * x for w, x in zip(model["weights"], z))
    risk = 1 / (1 + math.exp(-max(-60, min(60, score))))
    threshold = model["threshold"]
    flag = risk >= threshold
    return {"risk": risk, "flag": flag, "threshold": threshold, "model_id": model["model_id"],
            "reason": ("振动特征接近试验末段，建议复检" if flag else "未触发试验末段振动提示")
                      + "，点检硬约束仍有效"}
