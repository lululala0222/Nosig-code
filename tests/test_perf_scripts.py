"""Phase budgets must use worker seconds and references from matching runs."""
import contextlib
import io
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from phase_table import tables


class PhaseTable(unittest.TestCase):
    def test_parallel_efficiency_and_worker_phase_denominator(self):
        base = dict(config_hash="x", seed=1, hostname="h", compiler_flags="f", git_hash="g",
                    windows=2, events=100, extra={})
        rows = [dict(base, engine="serial", threads=1, wall_s=12)]
        for threads, wall in [(1, 10), (2, 6)]:
            rows.append(dict(base, engine="parallel", threads=threads, wall_s=wall,
                             phase_s={"event": 6, "lock": 3}))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            tables(rows)
        line = next(line.split() for line in out.getvalue().splitlines() if line.startswith("2 "))
        self.assertEqual(line[3:7], ["2.000", "83.333%", "50.000%", "25.000%"])

    def test_different_config_does_not_supply_a_reference(self):
        common = dict(seed=1, windows=1, events=1, extra={})
        rows = [dict(common, config_hash="a", engine="serial", wall_s=12),
                dict(common, config_hash="b", engine="parallel", threads=2, wall_s=6, phase_s={})]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            tables(rows)
        line = next(line.split() for line in out.getvalue().splitlines() if line.startswith("2 "))
        self.assertEqual(line[3:5], ["NA", "NA"])

    def test_different_instrumentation_build_does_not_supply_a_reference(self):
        common = dict(config_hash="a", seed=1, windows=1, events=1)
        rows = [dict(common, engine="serial", wall_s=12, extra={"instrumented": True}),
                dict(common, engine="parallel", threads=2, wall_s=6, phase_s={},
                     extra={"instrumented": False})]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            tables(rows)
        line = next(line.split() for line in out.getvalue().splitlines() if line.startswith("2 "))
        self.assertEqual(line[3:5], ["NA", "NA"])


if __name__ == "__main__":
    unittest.main()
