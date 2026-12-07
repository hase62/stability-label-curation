import random
import unittest

import numpy as np

from distributed_metrics import component_counts, metric_vectors
from merge_draws import contrast


class CommonDraws(unittest.TestCase):
    def test_sorted_component_multiplicities_match_original(self):
        groups=["02","00","01","00","02"]
        inverse,draws=component_counts(groups,20)
        self.assertEqual(inverse.tolist(),[2,0,1,0,2])
        rng=random.Random(262742)
        expected=[np.bincount([rng.randrange(3) for _ in range(3)],minlength=3) for _ in range(20)]
        np.testing.assert_array_equal(draws,expected)

    def test_perfect_and_reversed_share_valid_draws(self):
        y=np.array([0,1,0,1])
        groups=["Z","Z","Y","Y"]
        good=np.array([0.1,.8,.2,.6])
        a,v,h=metric_vectors(y,good,groups,30)
        b,w,j=metric_vectors(y,1-good,groups,30)
        self.assertEqual(h,j)
        self.assertAlmostEqual(a["AP"],1.0)
        self.assertAlmostEqual(b["AUROC"],0.0)
        np.testing.assert_allclose(v[:,1]-w[:,1],np.ones(30))

    def test_contrasts_pair_seed_and_draw_before_averaging(self):
        values={
            ("H",42):np.array([1.,3.,5.,7.]),
            ("H",123):np.array([2.,4.,6.,8.]),
            ("R1",42):np.array([.1,.2,.3,.4]),
            ("R1",123):np.array([.5,.6,.7,.8]),
            ("R2",42):np.array([4.,3.,2.,1.]),
            ("R2",123):np.array([1.,2.,3.,4.]),
        }
        expected=np.mean(
            [values["H",s]-(values["R1",s]+values["R2",s])/2 for s in (42,123)],
            axis=0)
        np.testing.assert_array_equal(contrast(values,"H",["R1","R2"],[42,123]),expected)


if __name__=="__main__":
    unittest.main()
