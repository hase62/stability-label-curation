"""Fetch and unpack only the tracked public experiment tree."""
from __future__ import annotations

import io
from pathlib import Path, PurePosixPath
import subprocess
import tempfile
import zipfile


def unpack_experiment(blob: bytes, destination: Path) -> None:
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        entries = archive.infolist()
        if len(entries) != len({item.filename for item in entries}):
            raise ValueError("Duplicate entries in public snapshot")
        for item in entries:
            path = PurePosixPath(item.filename)
            mode = (item.external_attr >> 16) & 0o170000
            if (path.is_absolute() or ".." in path.parts or "\\" in item.filename
                    or mode not in (0,0o100000,0o040000)):
                raise ValueError("Unsafe public snapshot entry")
        archive.extractall(destination)


def fetch(run: Path):
    from protocol import git
    from results import RESULT_PATH, git_command

    repo = run/"publication"
    if not repo.is_dir():
        subprocess.run(["git","clone","--no-tags","--single-branch","--branch","main","--no-checkout",
                        git("remote","get-url","origin"),str(repo)],check=True,timeout=150)
    git_command(["fetch","--no-tags","origin","main"],repo)
    head = git("rev-parse","origin/main",cwd=repo)
    tree = run/"downloaded"/head
    if not tree.is_dir():
        relative = RESULT_PATH.parent
        archive = subprocess.check_output(["git","-C",str(repo),"archive","--format=zip",f"{head}:{relative}"],
                                          timeout=150)
        tree.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="publication-",dir=tree.parent) as temp:
            extract = Path(temp)/"tree"
            destination = extract/relative
            destination.mkdir(parents=True)
            unpack_experiment(archive,destination)
            extract.rename(tree)
    return repo,head,tree
