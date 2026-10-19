#!/usr/bin/env python3
"""
Module: scripts/clear_finished_workbench.py
Purpose: Clear finished Voyager 1 transect folders from the Workbench (the
         driver's local processing folder) once the NAS holds what matters.
         A folder goes only when every check passes, in this order: it sits
         in a finished batch on the Workbench, nothing is using it, nothing
         points into it, its manual edit was uploaded and verified, its
         source footage is on the NAS, and its frames are on the Shelf.
         With --yes the checks run again right before each removal, in the
         same run, and only a folder that passed is removed. The pre-edit
         model inside the folder goes with it; the Shelf holds the edited one.
         The checks live in voyagertools/workbench_gates.py, shared with the
         Atlas control panel; this file is the command line over them.
Inputs:  one or more batch ids (batch_YYYYMMDD-HHMMSS) or transect folder
         paths; --yes and --initials to remove; --fresh-checksum to reread
         every frame on both sides. Reads the driver's config/nas.yaml and
         runs/<batch>/batch.json, the TCRMP 3D registry, the manual edit job
         and upload records, and read-only ssh listings of the NAS.
Outputs: one verdict per folder on stdout; with --yes, each passing folder
         removed and one row appended to the platform processing log.
"""
from __future__ import annotations

import argparse
import glob
import os
import sys
from pathlib import Path

CLONE_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CLONE_ROOT))
from voyagertools import workbench_gates as wg  # noqa: E402


def targets(args_targets: list[str], workbench_root: str) -> list[str]:
    """Transect folder paths for the batch ids and folder paths given on the command line."""
    out = []
    for item in args_targets:
        if wg.BATCH_NAME.match(item):
            found = sorted(p for p in glob.glob(os.path.join(workbench_root, item, "turn*", "*_3D"))
                           if os.path.isdir(p) and not os.path.islink(p))
            if not found:
                raise SystemExit(f"{item} holds no transect folder under {workbench_root}.")
            out += found
        else:
            out.append(item)
    return out


def report(verdict: dict) -> None:
    """Print one folder's verdict, one line per check that ran."""
    outcome = "PASSES, can be cleared" if verdict["passed"] else "KEPT"
    print(f"\n{verdict['path']}  ({verdict['bytes'] / wg.BYTES_PER_GB:,.1f} GB): {outcome}")
    for check in verdict["checks"]:
        if check["passed"] is not None:
            print(f"  [{'ok' if check['passed'] else 'NO'}] {check['label']}: {check['sentence']}")


def parse_args(argv: list[str]) -> argparse.Namespace:
    """The command line: targets, --yes, --initials, --fresh-checksum."""
    p = argparse.ArgumentParser(description=__doc__.split("Inputs:")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("targets", nargs="+", help="batch ids (batch_YYYYMMDD-HHMMSS) or transect folder paths")
    p.add_argument("--yes", action="store_true", help="remove every folder that passes; without it nothing is removed")
    p.add_argument("--initials", default="", help="two to four capital letters, required with --yes")
    p.add_argument("--fresh-checksum", action="store_true", help="also reread every frame on both sides (hours per batch)")
    args = p.parse_args(argv)
    args.initials = args.initials.strip().upper()
    if args.yes and not wg.INITIALS.match(args.initials):
        p.error("--yes needs --initials, two to four letters")
    return args


def run(args: argparse.Namespace, deps: wg.Deps) -> int:
    """Check every target, remove the passing ones when asked; returns the exit code."""
    verdicts = [wg.check_folder(path, deps) for path in targets(args.targets, deps.workbench_root)]
    for verdict in verdicts:
        report(verdict)
    passing = [v for v in verdicts if v["passed"]]
    print(f"\nStep 1 complete: {len(passing)} of {len(verdicts)} folders pass, "
          f"{sum(v['bytes'] for v in passing) / wg.BYTES_PER_GB:,.1f} GB.")
    if not args.yes:
        print("Dry run: nothing was removed.")
        return 0
    failed, freed = 0, 0
    for verdict in passing:
        result = wg.clear_folder(verdict, deps, args.initials)
        if result["removed"]:
            freed += result["bytes"]
            print(f"Removed {result['path']}")
            if result["error"]:
                failed += 1
                print(result["error"])
        elif result["error"].startswith("Could not remove"):
            failed += 1
            print(result["error"])
        else:
            print(f"Kept {verdict['path']}: a check failed on the second pass. {result['error']}")
    print(f"Step 2 complete: {freed / wg.BYTES_PER_GB:,.1f} GB freed, {failed} removals failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    parsed = parse_args(sys.argv[1:])
    try:
        sys.exit(run(parsed, wg.real_deps(parsed.fresh_checksum)))
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc
