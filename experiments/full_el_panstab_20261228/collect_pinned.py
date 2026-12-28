#!/usr/bin/env python3
"""Use the corrected GitHub transport with an already sealed PanStab checkout."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

from remote_snapshot import fetch

PATCH = Path(__file__).resolve()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Frozen experiment directory containing run.py")
    parser.add_argument("command", choices=("postprocess","collect","finalize","start","resume"))
    args, forwarded = parser.parse_known_args()
    if args.command in {"start","resume"} and PATCH.with_name("EXECUTION_HOLD.md").is_file():
        parser.error("The PanStab mask handoff is on execution hold. See EXECUTION_HOLD.md.")
    source = args.source.resolve(strict=True)
    if source == PATCH.parent:
        parser.error("Point --source at the checkout named in the mask handoff")
    sys.path.insert(0,str(source))

    import results
    import run

    if Path(run.__file__).resolve() != source/"run.py":
        raise ValueError("This is not the requested pinned runner")
    results.published_tree = fetch

    # Keep the authorized runner and isolated scientific worker entry points.
    original = run.child_command
    def command(config, action, extra=()):
        argv = original(config,action,extra)
        if action=="postprocess":
            return [argv[0],str(PATCH),"--source",str(source),*argv[2:]]
        return argv
    run.child_command = command
    sys.argv = [str(source/"run.py"),args.command,*forwarded]
    run.main()


if __name__=="__main__":
    main()
