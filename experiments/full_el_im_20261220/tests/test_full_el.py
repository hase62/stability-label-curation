import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import inputs
import protocol as p
import results as r


class FullEL(unittest.TestCase):
    def test_assignment(self):
        p.validate_plan()
        self.assertEqual(len(p.assigned("Z790")),7)
        self.assertEqual(len(p.assigned("Z690-1")),14)
        self.assertFalse(set(p.assigned("Z790")) & set(p.assigned("Z690-1")))
        self.assertEqual(p.assigned("Z790"),["R1_42","H_123","A_456","R4_42","R5_42","R2_123","R3_456"])

    def test_exposure(self):
        index=inputs.Proximity(["ABCDEFGHI"],2)
        for pep in ("ABCDEFGHI","AXCDEFGYI","ABCDEFYYI"):
            self.assertTrue(index(pep))
        for pep in ("ABEDEFYYI","ABCDEFGHIJ","ABCDEFGH"):
            self.assertFalse(index(pep))

    def test_partition_all_hla_and_existing_groups(self):
        arr=np.array([(1,0,0,0),(2,0,1,1),(3,1,0,1),(4,2,1,0),
                      (5,3,1,0),(6,4,0,0),(7,4,1,1)],dtype=inputs.DTYPE)
        train,val=inputs.partition(arr,["AAA","ACC","AAC","CCC","CCG"],{"AAA":True,"CCG":False},None)
        self.assertEqual(set(val["row"]),{1,2})
        self.assertEqual(set(train["row"]),{3,4,5,6,7})
        self.assertFalse(set(train["pep"]) & set(val["pep"]))

    def test_sampler_accounting(self):
        a=np.array([(i,i,0,int(i%4==0)) for i in range(40)],dtype=inputs.DTYPE)
        tools=inputs.expected_sampler(a,np.array([8]*20+[14]*20),"EL")
        self.assertEqual(sum(c["batches"] for c in tools.values()),4)
        self.assertEqual(sum(c["sampled_positive"] for c in tools.values()),10)
        self.assertEqual(sum(c["sampled_negative"] for c in tools.values()),30)

    def test_paired_ties(self):
        labels=np.array([1,0,1,0])
        scores=np.array([.6,.6,.2,.2])
        kernel=r.kernel(labels,scores)
        both=kernel.metrics(np.ones(4,dtype=int),top_k=False)
        self.assertAlmostEqual(both["AP"],.5)
        self.assertAlmostEqual(both["AUROC"],.5)
        self.assertIsNone(kernel.metrics([1,0,2,0],top_k=False)["AP"])
        self.assertAlmostEqual(r.ppv(labels,scores,1),.5)
        diff=r.contrast(np.array([.7,np.nan]),np.array([.4,np.nan]),np.array([[.2,np.nan],[.4,np.nan]]))
        self.assertAlmostEqual(diff[0][0],.1)
        self.assertAlmostEqual(diff[1][0],-.3)
        self.assertTrue(np.isnan(diff[2][1]))

    def test_packet_bad_keys_and_incomplete(self):
        with tempfile.TemporaryDirectory() as d:
            tree=Path(d)
            for role,slug in p.ROLES.items():
                target=tree/r.RESULT_PATH/slug
                shared="R1_42"
                folder=target/shared
                folder.mkdir(parents=True)
                p.put(folder/"receipt.json",{"placeholder":1})
                p.put(target/"manifest.json",{"keys":{shared:p.sha(folder/"receipt.json")},
                      "experiment":p.EXPERIMENT,"role":role,"implementation":"fixed"})
            def fake(path,role,key,marker,lock):
                p.need(key in p.assigned(role),"wrong role")
                return "valid"
            with patch.object(r,"validate_packet",new=fake):
                found,bad=r.collect_tree(tree,{"implementation_commit":"fixed"},{})
                self.assertEqual(found,{"R1_42":"valid"})
                self.assertEqual(bad,{"Z690-1/R1_42":"wrong role"})
                self.assertEqual(len(p.KEYS-set(found)),20)
                with self.assertRaisesRegex(ValueError,"precisely"):
                    r.integrated(tree,found,bad,"hash")
            with patch.object(r,"validate_packet",return_value="valid"):
                found,bad=r.collect_tree(tree,{"implementation_commit":"fixed"},{})
                self.assertEqual(len(found),1)
                self.assertIn("Duplicate",bad["Z690-1/R1_42"])
            found,bad=r.collect_tree(tree,{"implementation_commit":"changed"},{})
            self.assertFalse(found)
            self.assertEqual(set(bad),set(p.ROLES))

    def test_verified_zip(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d)
            p.text(base/"report.md","private details absent\n")
            v=r.zip_report(base, base/"test.zip",[base/"report.md"])
            self.assertEqual(v["members"],2)
            self.assertEqual(v["sha256"],p.sha(base/"test.zip"))


if __name__=="__main__":
    unittest.main()
