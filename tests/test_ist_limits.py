"""回归 IST 上已实测的 Python 限制和平台使用的示例参数。"""
import builtins
import json
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest
from ist.build import build


class PlatformLimits(unittest.TestCase):
    def test_end_to_end_without_divmod(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            build(root)
            allowed = vars(builtins).copy()
            allowed.pop("divmod")
            scope = {"__builtins__": allowed}
            src = (root/"machina_plan.py").read_text()
            exec(compile(src, "machina_plan.py", "exec"), scope)
            args = json.loads((Path(__file__).resolve().parents[1]/"ist/plan_example.json").read_text())
            result = scope["main"](**args)
            self.assertEqual(result["status"], "awaiting_choice")
            self.assertEqual(result["candidates"]["urgent"]["report"]["change_rate"], .4)
            self.assertIn(["M3", "WO103-1", "D1 19:30", "D2 01:30"],
                          result["candidates"]["urgent"]["plan"])
