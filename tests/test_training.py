"""仅用标准库核对离线训练产物、轴承留出和真信号推理。"""
import csv
import io
import json
from pathlib import Path
import unittest
import zipfile

from training.inference import features_from_axes, predict_risk

ROOT = Path(__file__).resolve().parents[1]
ZIP = ROOT / "data/raw/xjtu.zip"


def artifact(stem):
    return json.loads((ROOT / "training" / (stem + ".json")).read_text(encoding="utf-8"))


class TrainingTests(unittest.TestCase):
    def test_split(self):
        metrics = artifact("metrics")
        groups = metrics["split"]
        bearings = [b for part in groups.values() for b in part]
        self.assertEqual(len(bearings), len(set(bearings)))
        files = metrics["source"]["files"]
        self.assertTrue(all(files[b]["contiguous"] for b in bearings))
        self.assertNotIn("Bearing2_3", bearings)
        self.assertEqual(sum(files[b]["count"] for b in bearings), 1268)
        for model in metrics["models"].values():
            self.assertEqual(set(model["per_bearing"]), set(groups["test"]))
            self.assertEqual(model["test"]["n"], 284)
            self.assertEqual(sum(model["test"]["confusion"][1]), 58)
        self.assertLess(metrics["max_export_error"], 1e-5)

    def test_portable_scores(self):
        for name, sample in artifact("examples").items():
            output = predict_risk(sample["features"])
            self.assertEqual(output, predict_risk(sample["features"], artifact("model")))
            self.assertEqual(output["flag"], name == "late")
            self.assertAlmostEqual(output["risk"], sample["risk"])
            self.assertEqual(output["model_id"], sample["model_id"])

    def test_invalid_reading(self):
        for vector in ([0]*8, [1]*7, [1]*7 + [-1], [float("nan")]*8, [float("inf")]*8):
            with self.assertRaises(ValueError):
                predict_risk(vector)
        with self.assertRaises(ValueError):
            features_from_axes([1], [2])

    @unittest.skipUnless(ZIP.is_file(), "复算原始波形需下载 XJTU-SY 镜像")
    def test_raw_signals_reproduce_export(self):
        with zipfile.ZipFile(ZIP) as archive:
            for sample in artifact("examples").values():
                path = f"35Hz12kN/{sample['bearing']}/{sample['record']}.csv"
                with archive.open(path) as f:
                    rows = csv.reader(io.TextIOWrapper(f, encoding="utf-8"))
                    next(rows)
                    pairs = [(float(a), float(b)) for a, b in rows]
                extracted = features_from_axes(*zip(*pairs))
                for observed, expected in zip(extracted, sample["features"]):
                    # 训练缓存先转 float32，标准库直接读 float64。
                    self.assertAlmostEqual(observed, expected, delta=5e-6)
                self.assertAlmostEqual(predict_risk(extracted)["risk"], sample["risk"], delta=1e-5)


if __name__ == "__main__":
    unittest.main()
