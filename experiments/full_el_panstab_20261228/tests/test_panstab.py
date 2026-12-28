from decimal import Decimal
from pathlib import Path
import tempfile
import zipfile
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from protocol import PLAN, validate_plan
from gate import Exposures, spearman, gate_report
from inputs import select_masks
from predictor import parse_stability
from handoff import inspect_zip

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

    def test_official_optional_experimental_column(self):
        official=FIXTURE.replace("Stab BindLevel","Stab Exp_stab BindLevel")
        self.assertEqual(len(parse_stability(official,HLA,["AAAAAAAA","AAAAAAAL"])),2)

    def test_primary_shortfall_and_independence(self):
        p=[]; scores={}
        for allele,length,size in [(HLA,9,16),("HLA-A*03:01",9,13),(HLA,10,16),("HLA-A*03:01",11,16)]:
            for i in range(size):
                pep="A"*(length-2)+f"{i:02}"
                p.append({"hla":allele,"peptide":pep,"assay":"SPA","temperature_C":"37","measured_hours":str(i+1)})
                scores[allele,pep]=Decimal(i)
        report,_=gate_report(p,scores,False,set(),True)
        self.assertEqual(report["status"],"FAIL")
        self.assertEqual(report["primary_groups"]["AB_9"]["n"],29)
        self.assertEqual(report["primary_groups"]["AB_non9"]["n"],32)
        self.assertIn("Training-source independence could not be established",report["reasons"])
        p.append({"hla":"HLA-A*03:01","peptide":"AAAAAAA13","assay":"SPA","temperature_C":"37","measured_hours":"14"})
        scores["HLA-A*03:01","AAAAAAA13"]=Decimal(13)
        report,_=gate_report(p,scores,True,set(),True)
        self.assertEqual(report["status"],"PASS_WITH_EXTRAPOLATION")

    def test_private_zip_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"evil.zip"
            with zipfile.ZipFile(path,"w") as arch:
                arch.writestr("../other",b"unsafe")
                arch.writestr("SHA256SUMS.txt","")
            with self.assertRaisesRegex(ValueError,"Unsafe ZIP member"):
                inspect_zip(path,Path(root)/"out")

    def test_remote_snapshot_extracts_experiment_tree_and_refuses_traversal(self):
        import io
        from remote_snapshot import unpack_experiment
        with tempfile.TemporaryDirectory() as root:
            data = io.BytesIO()
            with zipfile.ZipFile(data,"w") as archive:
                archive.writestr("results/z790/manifest.json",b"{}")
            path = Path(root)
            unpack_experiment(data.getvalue(),path)
            self.assertEqual((path/"results/z790/manifest.json").read_bytes(),b"{}")
            data = io.BytesIO()
            with zipfile.ZipFile(data,"w") as archive:
                archive.writestr("../escape",b"unsafe")
            with self.assertRaisesRegex(ValueError,"Unsafe public snapshot entry"):
                unpack_experiment(data.getvalue(),path)

    def test_full_integration_and_partial_refusal(self):
        import numpy as np
        from protocol import ARMS, KEYS, rows
        from results import STRATA, integrated
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory)
            (base/"prepared").mkdir()
            for name in ("population_by_stratum.csv","population_flow.json","sampler.json"):
                (base/"prepared"/name).write_text("fixture")
            packets={}
            for key in KEYS:
                arm, _=key.split("_")
                metric=.1+.01*ARMS.index(arm)
                points={tag:{"AP":metric,"AUROC":.5,"PPV10":metric,"PPV20":metric+.01} for tag in STRATA}
                draws={tag:np.array([[metric,.5,metric,metric],[metric+.01,.5,metric,metric],[np.nan,np.nan,np.nan,np.nan]]) for tag in STRATA}
                packets[key]=(points,draws,{tag:{2:"no_positive"} for tag in STRATA},
                              {"epochs":{"IM":[{"steps":1}],"EL":[{"steps":2}]}})
            with self.assertRaisesRegex(ValueError,"21 authenticated"):
                integrated(base,{k:v for k,v in packets.items() if k!="A_42"},{},"fixture")
            folder=integrated(base,packets,{},"fixture")
            self.assertEqual(len(rows(folder/"ABSOLUTE_METRICS.csv")),84)
            self.assertEqual(len(rows(folder/"PAIRED_BOOTSTRAP.csv")),128)
            self.assertTrue(all(r["invalid_draws"]=="1" for r in rows(folder/"PAIRED_BOOTSTRAP.csv")))
            self.assertEqual(len(rows(folder/"ABSOLUTE_METRICS_SEED_MEAN.csv")),28)

            early_keys = {k:v for k,v in packets.items() if k.split("_")[0] in {"A","H"}}
            early = integrated(base,early_keys,{},"fixture",early=True)
            self.assertEqual(len(rows(early/"ABSOLUTE_METRICS.csv")),24)
            self.assertEqual({r["contrast"] for r in rows(early/"PAIRED_BOOTSTRAP.csv")},{"H_minus_A"})
            self.assertEqual(len(rows(early/"PAIRED_BOOTSTRAP.csv")),16)

    def test_only_inherited_h123_uses_its_original_implementation(self):
        from results import fit_marker
        marker = {"implementation_commit":"campaign","fit_implementations":{"H_123":"original"}}
        self.assertEqual(fit_marker(marker,"H_123")["implementation_commit"],"original")
        self.assertEqual(fit_marker(marker,"R1_456")["implementation_commit"],"campaign")

    def test_exploratory_authorization_is_distinct_from_failure(self):
        from protocol import EXPERIMENT, HERE, checkpoint_storage, execution_gate, sha
        status = {"status":"EXPLORATORY_RELEASE","scope":EXPERIMENT,
                  "measured_gate":"FAIL","engineering_pass":True,
                  "measured_gate_sha256":"a"*64,"validation_zip_sha256":"b"*64,
                  "amendment_sha256":sha(HERE/"EXPLORATORY_RELEASE.md"),
                  "checkpoint_storage":checkpoint_storage()}
        execution_gate(status)
        for invalid in ({"status":"FAIL"},{"engineering_pass":False},{"measured_gate":"PASS"},
                        {"amendment_sha256":"c"*64},{"checkpoint_storage":{"recent":1}}):
            with self.assertRaises(ValueError):
                execution_gate({**status,**invalid})

    def test_h123_local_scope_cannot_expand(self):
        from protocol import EXPERIMENT, H123_GATE, H123_SCOPE, HERE, checkpoint_storage, execution_gate, sha
        status = {"status":H123_GATE,"scope":EXPERIMENT,"measured_gate":"FAIL","engineering_pass":True,
                  "measured_gate_sha256":"a"*64,"validation_zip_sha256":"b"*64,
                  "amendment_sha256":sha(HERE/"EXPLORATORY_RELEASE.md"),
                  "local_amendment_sha256":sha(HERE/"Z790_H123_ONLY.md"),"checkpoint_storage":checkpoint_storage(),
                  "execution_scope":H123_SCOPE}
        execution_gate(status)
        for invalid in ({"host":"Z690-1"},{"fits":["H_123","R1_456"]},{"transfer_allowed":True}):
            with self.assertRaises(ValueError):
                execution_gate({**status,"execution_scope":{**H123_SCOPE,**invalid}})

    def test_weighted_tie_precision_matches_expanded_sample(self):
        import numpy as np
        from results import kernel, ppv, weighted_precision
        labels = np.array([1,0,1,0,1])
        scores = np.array([1.,1.,.7,.6,.6])
        weights = np.array([1,11,5,7,1])
        got = weighted_precision(kernel(labels,scores),weights)
        for k in (10,20):
            self.assertAlmostEqual(got[f"PPV{k}"],ppv(np.repeat(labels,weights),np.repeat(scores,weights),k))
        self.assertIsNone(weighted_precision(kernel(labels,scores),np.ones(5,dtype=int))["PPV10"])

    def test_retire_requires_healthy_replacement_and_preserves_history(self):
        from protocol import put, read, sha
        from retention import retire
        with tempfile.TemporaryDirectory() as root:
            run = Path(root)
            key = "fixture"
            directory = run/"checkpoints"/key
            directory.mkdir(parents=True)
            for stage in ("EL","IM"):
                for epoch in (1,2,3):
                    path=directory/f"{stage}_{epoch:02d}.pt"
                    path.write_text(path.name)
                    record={"key":key,"stage":stage,"epoch":epoch,"boundary":{"test":1},"file_sha256":sha(path)}
                    put(path.with_suffix(".json"),record)
                    if stage=="EL" and epoch==3:
                        path.write_text("Corrupt state")
                        with self.assertRaisesRegex(ValueError,"authenticated replacement"):
                            retire(run,path,record,{"EL":3,"IM":3})
                        self.assertTrue((directory/"EL_01.pt").is_file())
                        path.write_text(path.name)
                    retire(run,path,record,{"EL":3,"IM":3})
            self.assertEqual(sorted(p.name for p in directory.glob("*.pt")),["EL_03.pt","IM_02.pt","IM_03.pt"])
            self.assertEqual(len(list(directory.glob("*.json"))),6)
            log = read(run/"checkpoint_retention"/key/"EL_01.json")
            self.assertEqual(log["state"],"RETIRED")
            self.assertEqual(log["file_sha256"],read(directory/"EL_01.json")["file_sha256"])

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
