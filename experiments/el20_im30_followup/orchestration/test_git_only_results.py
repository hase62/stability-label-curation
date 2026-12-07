import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

from collect_three import branch_checkout
from local_worker_handoff import author_zip
from integrate_three import safe_inventory


class ResultsTransport(unittest.TestCase):
    def test_reads_frozen_remote_ref_and_rejects_wrong_assignment(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t)
            git=root/"input"
            git.mkdir()
            admin=["git","-C",str(git),"-c","user.name=Test","-c","user.email=test@example.org"]
            def call(*args):
                return subprocess.run([*admin,*args],capture_output=True,text=True,check=True).stdout
            call("init","-b","results/el20-im30-win")
            prefix=git/"worker_results/win"
            fit=prefix/"fits/T_123"
            fit.mkdir(parents=True)
            (fit/"draw_metrics.npz").write_bytes(b"mocked content checked by digest")
            h=hashlib.sha256((fit/"draw_metrics.npz").read_bytes()).hexdigest()
            (fit/"metrics.json").write_text(json.dumps(dict(arm="T",seed=123,draws_artifact_sha256=h)))
            (prefix/"RESULTS_MANIFEST.json").write_text(json.dumps(dict(
                machine="WIN_WSL2",batch="202612062305",owner_matrix_sha256="owner",
                protocol_sha256="contract",input_release_sha256="release",
                results=[dict(arm="T",seed=123,status="COMPLETE")])))
            call("add","."); call("commit","-m","fixture")
            out=branch_checkout(root/"cache","WIN",{"T_123"},"contract","owner","release",str(git))
            meta=json.loads((out/"FETCHED.json").read_text())
            self.assertEqual(meta["commit"],call("rev-parse","HEAD").strip())
            self.assertEqual(meta["artifacts"]["fits/T_123/draw_metrics.npz"]["sha256"],h)
            with self.assertRaisesRegex(ValueError,"assignment"):
                branch_checkout(root/"wrong","WIN",{"D_123"},"contract","owner","release",str(git))

    def test_local_author_archive_checks_all_members(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t)
            x=root/"result.txt"
            x.write_text("aggregate data\n")
            z=root/"Paper_WIN.zip"
            author_zip(z,{x.name:x})
            with zipfile.ZipFile(z) as a:
                self.assertEqual(a.testzip(),None)
                self.assertEqual(a.read(x.name),x.read_bytes())

    def test_public_inventory_accepts_only_download_relative_owned_name(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/"inventory.json"
            data=dict(machine="WIN_WSL2",files=[dict(
                downloads_relative_path="Paper_Result.202612071111/Paper_WIN.202612071111.zip",
                bytes=24,sha256="a"*64)])
            p.write_text(json.dumps(data))
            self.assertEqual(safe_inventory(p,"WIN_WSL2")[0]["bytes"],24)
            data["files"][0]["downloads_relative_path"]="/etc/passwd"
            p.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                safe_inventory(p,"WIN_WSL2")


if __name__=="__main__":
    unittest.main()
