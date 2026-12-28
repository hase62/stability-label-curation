"""Journal retirement of verified epoch states in this experiment only."""
from pathlib import Path
import os

from protocol import need, put, read, sha, stamp


def sync_folder(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def retire(run, current_path, current, endpoints):
    directory = current_path.parent
    key = current["key"]
    need(directory == run/"checkpoints"/key, "Checkpoint retirement outside the fit")
    need(read(current_path.with_suffix(".json")) == current
         and sha(current_path) == current["file_sha256"], "Retirement requires an authenticated replacement")
    previous = []
    for stage in ("EL", "IM"):
        maximum = endpoints[stage]
        if stage == current["stage"]:
            maximum = current["epoch"]
        for epoch in range(1, maximum+1):
            path = directory/f"{stage}_{epoch:02d}.pt"
            if path.with_suffix(".json").exists():
                previous.append((stage,epoch,path))
        if stage == current["stage"]:
            break
    need(previous[-1][2] == current_path, "Retirement replacement is not the latest epoch")
    recent = {path for _,_,path in previous[-2:]}
    for stage,epoch,path in previous:
        if path in recent or epoch == endpoints[stage]:
            receipt = read(path.with_suffix(".json"))
            need(path.is_file() and sha(path)==receipt["file_sha256"],
                 "A protected checkpoint is missing or corrupt")
    for stage,epoch,path in previous:
        if path in recent or epoch == endpoints[stage]:
            continue
        log = run/"checkpoint_retention"/key/path.with_suffix(".json").name
        if not path.exists():
            need(log.is_file(), "An old checkpoint disappeared without retirement evidence")
            record = read(log)
            if record["state"] == "VERIFIED_FOR_RETIREMENT":
                put(log,{**record,"state":"RETIRED","retired_at":stamp()})
            continue
        receipt_file = path.with_suffix(".json")
        receipt = read(receipt_file)
        need((receipt["key"],receipt["stage"],receipt["epoch"],receipt["boundary"])
             == (key,stage,epoch,current["boundary"]) and sha(path)==receipt["file_sha256"],
             "Refusing to retire a checkpoint with an inconsistent receipt")
        record = {"state":"VERIFIED_FOR_RETIREMENT","key":key,"stage":stage,"epoch":epoch,
                  "file_sha256":receipt["file_sha256"],"bytes":path.stat().st_size,
                  "receipt_sha256":sha(receipt_file),"replacement":current_path.name,
                  "replacement_sha256":current["file_sha256"]}
        put(log,record)
        sync_folder(log.parent)
        sync_folder(log.parent.parent)
        sync_folder(run)
        path.unlink()
        sync_folder(directory)
        put(log,{**record,"state":"RETIRED","retired_at":stamp()})
        sync_folder(log.parent)
