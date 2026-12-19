import unittest
from training.cross_validate import folds


class SplitTest(unittest.TestCase):
    def test_no_bearing_leakage(self):
        names = [f"B{i}" for i in range(7)]
        groups = list(folds(names))
        for split in groups:
            self.assertCountEqual(sum(split.values(), []), names)
            self.assertEqual(len(split["validation"]), 1)
            self.assertEqual(len(split["test"]), 1)
        for key in ("validation","test"):
            self.assertCountEqual([s[key][0] for s in groups], names)
