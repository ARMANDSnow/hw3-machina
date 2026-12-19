"""回归 IST 上已实测的 Python 限制和平台使用的示例参数。"""
import builtins
import json
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest
from ist.build import build


class PlatformLimits(unittest.TestCase):
    def test_brief_matches_validated_numbers_and_flattened_notice(self):
        from ist.planner import main
        root = Path(__file__).resolve().parents[1]
        args = json.loads((root / "ist/plan_example.json").read_text())
        self.assertIn("D1 16:30 完工", main(**args)["brief"])
        args["notice"] = " ".join((root / "knowledge/notice.txt").read_text().splitlines())
        summary = main(**args)["brief"]
        self.assertIn("冻结清单仅含 WO101-1、WO102-1\n", summary)
        self.assertIn("仅可选择 urgent / stable，", summary)
        self.assertNotIn("protect", summary)
        with self.assertRaises(ValueError):
            main(**{**args, "stage": "select", "choice": "protect"})
        for text in ("MX-N01 v1", "D1 17:30 完工", "工期 1110 分钟", "变更 40%", "累计移动 180 分钟"):
            self.assertIn(text, summary)
        with self.assertRaises(ValueError):
            main(**{**args, "notice": args["notice"] + " 机床 M4"})
        brief = main(**{**args, "notice": "", "case_id": "conflict"})["brief"]
        self.assertLess(len(brief), 460)
        self.assertIn("仅可选择 urgent / protect / stable，", brief)
        self.assertIn("保护承诺 (protect)", brief)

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

    def test_live_maintenance_transcript_matches_replay(self):
        root = Path(__file__).resolve().parents[1]
        args = json.loads((root / "ist/plan_example.json").read_text())
        args["notice"] = (root / "knowledge/notice.txt").read_text()
        recorded = (root / "docs/evidence/ist-maintenance.txt").read_text().split("最终回复\n")[1].rstrip()
        with TemporaryDirectory() as tmp:
            import runpy
            build(Path(tmp))
            result = runpy.run_path(tmp + "/machina_plan.py")["main"](**args)
        self.assertEqual(result["brief"], recorded)
        self.assertEqual(result["status"], "awaiting_choice")
