"""Small synthetic instances. No network or external benchmark files required."""
from hashlib import sha256
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from experiments import fjsp
from experiments.fjsp import Step, benchmark, dispatch, parse, solve, validate


# Job 0 can use slower M1 and leave M0 to job 1. Both finish in three units.
BOTTLENECK = "2 2\n1 2 0 2 1 3\n1 1 0 3\n"
ROUTE = "2 2\n2 1 0 1 1 1 2\n1 1 1 3\n"


class FlexibleJobShopTests(unittest.TestCase):
    def test_uses_machine_specific_duration_instead_of_collapsing_to_minimum(self):
        instance = parse(BOTTLENECK)
        self.assertEqual(instance.jobs[0][0], {0: 2, 1: 3})
        self.assertEqual(validate(instance, dispatch(instance))["makespan"], 5)
        rows, stats = solve(instance)
        self.assertEqual(stats["status"], "OPTIMAL")
        self.assertEqual(stats["lower_bound"], 3)
        self.assertCountEqual(rows, [Step(0, 0, 1, 0, 3), Step(1, 0, 0, 0, 3)])
        self.assertEqual(validate(instance, rows)["processing_time"], 6)
        self.assertEqual(validate(instance, rows)["utilization"], 1)

    def test_machine_assignment_matches_independent_exhaustive_search(self):
        times = [(1, 4), (2, 3), (5, 1), (3, 4), (2, 5)]
        instance = parse("5 2\n" + "\n".join(f"1 2 0 {a} 1 {b}" for a, b in times))
        def span(assignment):
            loads = [0, 0]
            for machine, costs in zip(assignment, times):
                loads[machine] += costs[machine]
            return max(loads)
        expected = min(span(a) for a in product(range(2), repeat=len(times)))
        result = benchmark(instance, expected)
        self.assertEqual(result["cp_sat"]["makespan"], expected)
        self.assertEqual(result["cp_sat"]["gap_to_catalog"], 0)
        self.assertEqual(result["cp_sat"]["gap_to_bound"], 0)
        self.assertEqual(result["alternatives"], 10)
        self.assertEqual(result["machine_dependent_durations"], 5)

    def test_precedence_can_force_machine_idle_time(self):
        # Both jobs must process M0 then M1. No setup time between jobs.
        instance = parse("2 2\n2 1 0 3 1 1 2\n2 1 0 2 1 1 3")
        rows, stats = solve(instance)
        self.assertEqual(validate(instance, rows)["makespan"], 7)
        self.assertEqual(stats["objective"], 7)
        self.assertEqual(stats["lower_bound"], 7)

    def test_validator_rejects_infeasible_rows_even_if_span_is_plausible(self):
        instance = parse(ROUTE)
        a, b, c = Step(0, 0, 0, 0, 1), Step(0, 1, 1, 3, 5), Step(1, 0, 1, 0, 3)
        self.assertEqual(validate(instance, [b, c, a])["makespan"], 5)
        for error, rows in (
            ("duplicate", [a, b, c, c]),
            ("missing", [a, c]),
            ("unknown", [a, b, c._replace(job=2)]),
            ("negative index", [a, b, c._replace(operation=-1)]),
            ("predecessor", [a._replace(start=3, end=4), b, c]),
            ("overlap", [a, b._replace(start=2, end=4), c]),
            ("machine", [a._replace(machine=1), b, c]),
            ("duration", [a, b._replace(end=4), c]),
            ("negative start", [a._replace(start=-1, end=0), b, c]),
            ("wrong type", [a, b, c._replace(machine=True)]),
        ):
            with self.subTest(error=error), self.assertRaises(ValueError):
                validate(instance, rows)

    def test_parser_rejects_malformed_and_one_based_inputs(self):
        for text in ("", "1", "0 1", "1 2 3\n1 1 0 1", "2 2\n1 1 0 2", "1 2\n0",
                     "1 2\n1 0", "1 2\n1 2 0 1 0 2", "1 2\n1 1 2 3", "1 2\n1 1 -1 1",
                     "1 2\n1 1 0 0", "1 2\n1 1 0 -2", "1 2\n1 1 0", "1 2\n1 1 0 1 9"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse(text)

    def test_pinned_bytes_are_checked_before_parsing(self):
        with TemporaryDirectory() as temp, patch.object(fjsp.httpx, "get") as network:
            path = Path(temp) / "synthetic.txt"
            path.write_bytes(BOTTLENECK.encode())
            with patch.dict(fjsp.CHECKSUMS, {path.name: sha256(path.read_bytes()).hexdigest()}):
                self.assertEqual(fjsp._read(path.name, path.parent), BOTTLENECK)
                path.write_bytes(ROUTE.encode())
                with self.assertRaises(ValueError):
                    fjsp._read(path.name, path.parent)
            network.assert_not_called()
