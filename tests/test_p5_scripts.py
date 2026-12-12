"""Checks of the exact KS implementation and count comparison (standard library)."""
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from stat_equivalence import ks_test, mean_ci
from count_invariance import counts_equal


class Statistics(unittest.TestCase):
    def test_ks_extremes(self):
        self.assertEqual(ks_test([0] * 20, [0] * 20), (0., 1.))
        d, p = ks_test([0] * 20, [1] * 20)
        self.assertEqual(d, 1.)
        self.assertAlmostEqual(p, 2 / math.comb(40, 20), delta=1e-16)
        self.assertEqual(ks_test([0, 1], [2, 3]), (1., 1/3))

    def test_ci(self):
        mean, ci = mean_ci([1., 2., 3.])
        self.assertEqual(mean, 2.)
        self.assertAlmostEqual(ci[1] - mean, 4.302653 / math.sqrt(3))

    def test_counts_do_not_ignore_other_fields(self):
        a = {"events": 10, "counts": {"pairs": 3, "naive_reads": 1}}
        b = {"events": 10, "counts": {"pairs": 3}}
        self.assertTrue(counts_equal(a, b))
        self.assertFalse(counts_equal(a, {"events": 11, "counts": b["counts"]}))
        self.assertFalse(counts_equal(a, {"events": 10, "counts": {"pairs": 4}}))
        self.assertFalse(counts_equal(a, {"events": 10, "counts": {"pairs": 3, "extra": 0}}))
        self.assertFalse(counts_equal(a, {"events": 10, "counts": {"pairs": 3, "naive_reads": 2}}))


if __name__ == "__main__":
    unittest.main()
