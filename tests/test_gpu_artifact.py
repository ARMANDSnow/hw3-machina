from pathlib import Path
import json
import unittest
import zipfile
from training.inference import predict_risk


class GPUArtifactTest(unittest.TestCase):
    def test_downloaded_artifact(self):
        root = Path(__file__).resolve().parents[1] / "training"
        gpu = root / "colab-result"
        mac = json.loads((root / "metrics.json").read_text())
        with zipfile.ZipFile(gpu / "machina-results.zip") as z:
            for key in ("examples", "metrics", "model"):
                self.assertEqual(z.read("101/"+key+".json"), (gpu / (key+".json")).read_bytes())
        report = json.loads((gpu / "metrics.json").read_text())
        for k in ("seed","epochs","source","split"):
            self.assertEqual(mac[k],report[k])
        self.assertEqual(report["device"],"cuda")
        model = json.loads((gpu/"model.json").read_text())
        examples = json.loads((gpu/"examples.json").read_text())
        for row in examples.values():
            self.assertAlmostEqual(predict_risk(row["features"], model)["risk"], row["risk"])
