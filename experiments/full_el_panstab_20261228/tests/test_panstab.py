from decimal import Decimal
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from protocol import PLAN, validate_plan
from gate import Exposures, spearman, gate_report
from inputs import select_masks
from predictor import parse_stability

HLA="HLA-A*02:01"
FIXTURE="""# NetMHCstabpan version 1.0
# Input is in PEPTIDE format
 pos HLA peptide Identity Pred Thalf(h) %Rank_Stab BindLevel
 0 HLA-A*02:01 AAAAAAAA PEPLIST 0.200 0.50 1.0
 0 HLA-A*02:01 AAAAAAAL PEPLIST 0.500 1.00 0.5 <= SB
"""


class FrozenRecipe(unittest.TestCase):
    def test_plan(self):
        validate_plan()
        self.assertEqual(len(PLAN["legacy_a"]),3)

    def test_single_edit_in_both_directions(self):
        n=Exposures({"ACDEFGHIK"})
        self.assertEqual(n.edit("ACDEFGHIK"),"exact")
        self.assertEqual(n.edit("ACDEFGHIR"),"single_substitution")
        self.assertEqual(n.edit("ACDFGHIK"),"single_indel")
        self.assertEqual(n.edit("ACDKEFGHIK"),"single_indel")
        self.assertIsNone(n.edit("ACDEFGHNR"))
        self.assertTrue(n.hamming2("ACDEFGHNR"))

    def test_tie_and_undefined(self):
        self.assertEqual(spearman([1,2,2],[4,5,5]),1.0)
        self.assertIsNone(spearman([1,2],[5,5]))

    def test_panel_absence_is_failure(self):
        report,_=gate_report([],{},False,set(),True)
        self.assertEqual(report["status"],"FAIL")
        self.assertTrue(any("AB_non9" in x for x in report["reasons"]))

    def test_parser_and_strict_failures(self):
        keys=["AAAAAAAA","AAAAAAAL"]
        got=parse_stability(FIXTURE,HLA,keys)
        self.assertEqual(got[keys[1]],(Decimal("1.00"),Decimal(".50")))
        for malformed in (FIXTURE.replace("Thalf(h)","Combined"),
                          FIXTURE.replace("0.50 1.0","NaN 1.0"),
                          FIXTURE.replace("0.200","0.999"),
                          FIXTURE.replace("HLA-A*02:01","HLA-B*02:01"),
                          FIXTURE+FIXTURE.splitlines()[-1]+"\n"):
            with self.assertRaises(ValueError):
                parse_stability(malformed,HLA,keys)

    def test_strata_and_random_replay(self):
        fixture=[]
        scores={}
        for length in (8,9,10):
            for i in range(40):
                p="A"*(length-2)+f"{i:02}"
                fixture.append({"source_row_id":f"{length}-{i:02}","hla":HLA,"length":length,"peptide":p})
                scores[HLA,p]=Decimal(i//2)
        cuts,summary=select_masks(fixture,scores,PLAN["exclusion_seeds"])
        self.assertEqual(len(cuts["H"]),12)
        self.assertEqual(len({tuple(cuts[a]) for a in cuts if a.startswith("R")}),5)
        self.assertTrue(all(r["removed"]==4 for r in summary))
        self.assertEqual(cuts,select_masks(fixture,scores,PLAN["exclusion_seeds"])[0])
        with self.assertRaisesRegex(ValueError,"tied scores"):
            select_masks(fixture,dict.fromkeys(scores,Decimal(0)),PLAN["exclusion_seeds"])


if __name__=="__main__":
    unittest.main()
