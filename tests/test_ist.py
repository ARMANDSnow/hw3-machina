import json
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from ist.build import build
from demo import inputs

class StandaloneTest(unittest.TestCase):
    def test_standalone(self):
        with TemporaryDirectory() as temp:
            build(Path(temp))
            risk = runpy.run_path(temp + "/machina_risk.py")["main"]
            self.assertTrue(risk("late")["flag"])
            self.assertFalse(risk("early")["flag"])
            decide = runpy.run_path(temp + "/machina_plan.py")["main"]
            a, b = inputs("teacher"), inputs("urgent")
            args = [json.dumps({"snapshot": a["evidence"]["snapshot"], k: a[k] + b[k]})
                    for k in ["inventory", "tooling"]]
            for stage in ("inspect", "stock", "prepare", "full"):
                self.assertTrue(decide("teacher", stage, *args))
            self.assertEqual(len(decide("teacher", "options", *args)["candidates"]),2)
            self.assertEqual(len(decide("conflict", "options", *args)["candidates"]),3)
            selected = decide("conflict", "select", *args, choice="protect")
            self.assertEqual(selected["report"]["metrics"]["urgent_delay"], 60)
            self.assertTrue(selected["receipt"].startswith("B1|case=conflict|snapshot="))
            self.assertIn("|choice=protect|valid=1|", selected["receipt"])
            self.assertIn("|urgent_delay=60|original_delay=0|", selected["receipt"])
            self.assertEqual(len(selected["receipt"].split("|ops=")[1].split(",")), 7)
            with self.assertRaises(ValueError):
                decide("teacher", "select", *args)
            with self.assertRaises(ValueError):
                decide("teacher", "options", args[0], '{"snapshot":"other","tooling":[]}')
