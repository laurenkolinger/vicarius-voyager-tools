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
import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

CLONE_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CLONE_ROOT))
from voyagertools import clean_workbench as cw  # noqa: E402

VICARIUS_ROOT = Path(os.environ.get("VICARIUS_ROOT") or "/mnt/rip/vicarius_drive/vicarius")
DRIVER_CLONE = VICARIUS_ROOT / "modules" / "driver" / "github_repo"
NAS_YAML = DRIVER_CLONE / "config" / "nas.yaml"
RUNS_DIR = DRIVER_CLONE / "runs"
REGISTRY_LIB_DIR = VICARIUS_ROOT / "_METADATA" / "3d"
JOBS_DIR = REGISTRY_LIB_DIR / "manual_edit" / "jobs"
UPLOADS_DIR = REGISTRY_LIB_DIR / "manual_edit" / "uploads"
PROCESSING_LOG = VICARIUS_ROOT / "_METADATA" / "logs" / "processing_log.csv"

AST = timezone(timedelta(hours=-4))
BATCH_NAME = re.compile(r"^batch_\d{8}-\d{6}\Z")
TURN_NAME = re.compile(r"^turn(\d{3})\Z")
INITIALS = re.compile(r"^[A-Z]{2,4}\Z")
AST_STAMP = "%Y-%m-%d %H:%M AST"
# A deposit time is written to the minute, so a frame written in that same
# minute is still older than the checksum match that covered it.
DEPOSIT_STAMP_SLACK_S = 60
NS_PER_S = 10 ** 9
BYTES_PER_GB = 1e9
REMOTE_TIMEOUT_S = 900
CHECKSUM_TIMEOUT_S = 6 * 3600
METASHAPE_LOCK = "lock"
CHECKS = (("place", "Place"), ("in_use", "Not in use"), ("pointers", "Nothing points in"),
          ("manual_edit", "Manual edit uploaded"), ("footage", "Footage on the NAS"),
          ("frames", "Frames on the Shelf"))
LOCATION_COLUMNS = ("video_location", "processing_location", "output_location")


class CheckFailed(Exception):
    """One check did not pass; the message is the sentence shown for it."""


@dataclass
class Deps:
    """Everything the checks read, injectable for tests."""
    workbench_root: str
    excluded_roots: dict
    nas_host: str
    source_roots: list
    running_batch: str
    rows: list
    jobs: list
    uploads: list
    load_batch: Callable[[str], dict]
    nas_listing: Callable[[str], dict]
    nas_sizes: Callable[[list], dict]
    is_live: Callable[[dict], bool]
    processes_inside: Callable[[str], list]
    fresh_checksum: Callable[[str, str], tuple] | None = None
    rmtree: Callable[[str], None] | None = None
    append_log: Callable[[dict], None] | None = None


@dataclass
class Folder:
    """One transect folder and the batch record that made it."""
    path: str
    batch_id: str
    turn: dict
    name: str
    shelf_path: str
    readable_ids: list
    psx: str
    bytes: int = 0
    results: list = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """True when every check ran and passed."""
        return len(self.results) == len(CHECKS) and all(ok for _key, ok, _line in self.results)


def inside(path: str, root: str) -> bool:
    """True when `path` is `root` or lies under it."""
    path, root = os.path.normpath(path), os.path.normpath(root)
    return path == root or path.startswith(root.rstrip("/") + "/")


def local_listing(folder: str) -> dict:
    """{relative path: (bytes, mtime second)} for every regular file under `folder`."""
    out = {}
    for root, _dirs, files in os.walk(folder):
        for name in files:
            full = os.path.join(root, name)
            st = os.lstat(full)
            if not os.path.islink(full):
                out[os.path.relpath(full, folder)] = (st.st_size, int(st.st_mtime))
    return out


def parse_ast(stamp: str) -> float:
    """Epoch seconds for a 'YYYY-MM-DD HH:MM AST' stamp; raises CheckFailed when it does not parse."""
    try:
        return datetime.strptime(str(stamp), AST_STAMP).replace(tzinfo=AST).timestamp()
    except ValueError as exc:
        raise CheckFailed(f"The time {stamp!r} in the batch record does not parse.") from exc


def resolve_folder(path: str, deps: Deps) -> Folder:
    """The Folder for a transect folder path, after the place check; raises CheckFailed with the reason."""
    try:
        real = cw.anchored(path, [deps.workbench_root], exclude_roots=deps.excluded_roots)
    except (TypeError, ValueError) as exc:
        raise CheckFailed(str(exc)) from exc
    parts = Path(os.path.relpath(real, os.path.realpath(deps.workbench_root))).parts
    if len(parts) != 3 or not BATCH_NAME.match(parts[0]) or not TURN_NAME.match(parts[1]):
        raise CheckFailed(f"{real} is not a Voyager 1 transect folder of the form batch_*/turnNNN/<SITE>_T<N>_3D.")
    batch_id, turn_name, name = parts
    if batch_id == deps.running_batch:
        raise CheckFailed(f"{batch_id} is the batch the driver is running now.")
    batch = deps.load_batch(batch_id)
    turn_id = int(TURN_NAME.match(turn_name).group(1))
    turn = next((t for t in batch.get("turns") or [] if t.get("id") == turn_id), None)
    if turn is None or name not in (turn.get("shelf") or {}):
        raise CheckFailed(f"The record of {batch_id} has no Shelf copy for {turn_name}/{name}.")
    if turn.get("status") != "done":
        raise CheckFailed(f"{turn_name} of {batch_id} is {turn.get('status')!r}, not done.")
    entry = next((d for d in turn.get("deposit_set") or [] if os.path.basename(str(d.get("processing_location"))) == name), {})
    psx = [os.path.basename(p) for p in glob.glob(os.path.join(real, "*.psx"))]
    if len(psx) != 1:
        raise CheckFailed(f"{real} holds {len(psx)} project files; exactly one is expected.")
    if not entry.get("readable_ids"):
        raise CheckFailed(f"The record of {batch_id} names no timepoints for {name}.")
    return Folder(real, batch_id, turn, name, turn["shelf"][name], list(entry["readable_ids"]), psx[0])


def check_in_use(f: Folder, deps: Deps) -> str:
    """Pass when no run holds the folder's processing lock and no process works inside it."""
    if deps.is_live({"processing_location": f.path}):
        raise CheckFailed("A live run holds the folder's processing lock.")
    users = deps.processes_inside(f.path)
    if users:
        raise CheckFailed(f"Processes are using the folder: {', '.join(users[:5])}.")
    return "No run holds its lock and no process has it open."


def check_pointers(f: Folder, deps: Deps) -> str:
    """Pass when no registry row and no unfinished manual edit job points inside the folder."""
    for row in deps.rows:
        for column in LOCATION_COLUMNS:
            _host, where = cw.split_location(row.get(column))
            if where and inside(where, f.path):
                raise CheckFailed(f"The registry row {row.get('readable_id')} has its {column} inside the folder.")
    for job in deps.jobs:
        if job.get("phase") == "done":
            continue
        for row in job.get("rows") or []:
            if row.get("local_path") and inside(str(row["local_path"]), f.path):
                raise CheckFailed(f"Manual edit job {job.get('job_id')} still uses a path inside the folder.")
    return "No registry row and no open manual edit job points into it."


def latest_project(f: Folder, deps: Deps) -> tuple[dict, dict]:
    """(job, project record) of the newest manual edit job that holds this psx; raises CheckFailed when none does."""
    found = [(str(j.get("created_at")), j) for j in deps.jobs if f.psx in (j.get("projects") or {})]
    if not found:
        raise CheckFailed(f"No manual edit job holds {f.psx}.")
    job = max(found, key=lambda pair: pair[0])[1]
    return job, job["projects"][f.psx]


def verified_upload(f: Folder, job: dict, deps: Deps) -> dict:
    """The newest upload item that wrote this psx to this folder's Shelf path and passed its checksum check."""
    items = [i for u in deps.uploads for i in u.get("items") or []
             if i.get("job_id") == job.get("job_id") and i.get("psx") == f.psx and i.get("state") == "uploaded"]
    if not items:
        raise CheckFailed(f"No finished upload of {f.psx} from job {job.get('job_id')} is on record.")
    item = max(items, key=lambda i: str(i.get("finished_at")))
    verify = item.get("verify") or {}
    if not (verify.get("passed") is True and verify.get("mode") == "strict"):
        raise CheckFailed(f"The upload of {f.psx} did not pass its checksum check.")
    if item.get("shelf_path") != f.shelf_path:
        raise CheckFailed(f"The upload of {f.psx} went to {item.get('shelf_path')}, not {f.shelf_path}.")
    return item


def check_shelf_unchanged(f: Folder, identity: dict, deps: Deps) -> None:
    """Raise CheckFailed unless the Shelf project still has the size, file count and time the upload recorded."""
    stem = f.psx[:-len(".psx")]
    listing = deps.nas_listing(f"{f.shelf_path}/{stem}.files")
    listing.pop(METASHAPE_LOCK, None)
    psx = deps.nas_listing(f.shelf_path).get(f.psx)
    count, total = len(listing), sum(size for size, _t in listing.values())
    if (count, total) != (identity.get("files_count"), identity.get("files_bytes")):
        raise CheckFailed(f"The Shelf project of {f.psx} changed after its upload ({count} files, {total} bytes).")
    if psx is None or psx != (identity.get("psx_size"), int(identity.get("psx_mtime_ns", 0)) // NS_PER_S):
        raise CheckFailed(f"The Shelf copy of {f.psx} is not the file the upload wrote.")


def check_manual_edit(f: Folder, deps: Deps) -> str:
    """Pass when the newest manual edit of this transect is done, uploaded, checksum-verified and still on the Shelf."""
    job, project = latest_project(f, deps)
    if project.get("state") != "done" or not project.get("uploaded_at"):
        raise CheckFailed(f"Manual edit of {f.psx} is {project.get('state')!r}, not uploaded.")
    item = verified_upload(f, job, deps)
    want = f"{deps.nas_host}:{f.shelf_path}"
    by_id = {r.get("readable_id"): r for r in deps.rows}
    for rid in f.readable_ids:
        row = by_id.get(rid) or {}
        if row.get("manual_edit_status") != "done" or row.get("processing_location") != want:
            raise CheckFailed(f"The registry row {rid} is not marked done on the Shelf copy.")
    check_shelf_unchanged(f, project.get("uploaded_identity") or {}, deps)
    return (f"Job {job.get('job_id')} uploaded it {project['uploaded_at'][:16].replace('T', ' ')} AST; "
            f"the checksum check passed {item['verify'].get('checked_at')}; the Shelf copy is unchanged.")


def footage_paths(f: Folder, deps: Deps) -> list[str]:
    """Every source video part of the folder's timepoints, as NAS paths; raises CheckFailed for one off the NAS."""
    by_id = {r.get("readable_id"): r for r in deps.rows}
    paths = []
    for rid in f.readable_ids:
        row = by_id.get(rid) or {}
        host, where = cw.split_location(row.get("video_location"))
        if host != deps.nas_host or not any(inside(where, root) for root in deps.source_roots):
            raise CheckFailed(f"The footage of {rid} is not on the NAS archive ({row.get('video_location')!r}).")
        parts = [p.strip() for p in str(row.get("original_videos") or "").split(";") if p.strip()]
        if not parts:
            raise CheckFailed(f"The registry row {rid} names no source video.")
        paths += [f"{where.rstrip('/')}/{p}" for p in parts]
    return paths


def check_footage(f: Folder, deps: Deps) -> str:
    """Pass when every source video exists on the NAS, not empty, at the size recorded when it was pulled."""
    paths = footage_paths(f, deps)
    sizes = deps.nas_sizes(paths)
    recorded = f.turn.get("source_sizes") or {}
    for path in paths:
        if not sizes.get(path):
            raise CheckFailed(f"The source video {path} is missing or empty on the NAS.")
        if path in recorded and int(recorded[path]) != sizes[path]:
            raise CheckFailed(f"The source video {path} is {sizes[path]} bytes; {recorded[path]} were pulled.")
    total = sum(sizes[p] for p in paths) / BYTES_PER_GB
    return f"{len(paths)} source videos, {total:,.1f} GB, are on the NAS at the sizes pulled."


def check_frames(f: Folder, deps: Deps) -> str:
    """Pass when every frame is on the Shelf by name, size and time, covered by the deposit checksum and unchanged since.

    With deps.fresh_checksum set, every frame is also reread on both sides.
    """
    deposit = (((f.turn.get("verify") or {}).get("deposit") or {}).get("per_folder") or {}).get(f.name) or {}
    if not (deposit.get("passed") is True and deposit.get("mode") == "strict"):
        raise CheckFailed("The deposit of this folder has no passing checksum match on record.")
    local = local_listing(os.path.join(f.path, "frames"))
    if not local:
        raise CheckFailed("The folder holds no frames.")
    shelf = deps.nas_listing(f"{f.shelf_path}/frames")
    for rel, entry in local.items():
        if shelf.get(rel) != entry:
            raise CheckFailed(f"The frame {rel} is missing on the Shelf or differs in size or time.")
    if max(t for _s, t in local.values()) > parse_ast(deposit.get("checked_at")) + DEPOSIT_STAMP_SLACK_S:
        raise CheckFailed("A frame changed after the deposit checksum match.")
    line = (f"{len(local):,} frames, {sum(s for s, _t in local.values()) / BYTES_PER_GB:,.1f} GB, match the Shelf "
            f"by name, size and time; the checksum match of {deposit['checked_at']} covered them.")
    if deps.fresh_checksum:
        clean, problems = deps.fresh_checksum(os.path.join(f.path, "frames") + "/", f"{f.shelf_path}/frames/")
        if not clean:
            raise CheckFailed(f"A fresh checksum found differences: {'; '.join(problems[:3])}.")
        line += " A fresh checksum of every frame matched too."
    return line


GATES = {"in_use": check_in_use, "pointers": check_pointers, "manual_edit": check_manual_edit,
         "footage": check_footage, "frames": check_frames}


def check(path: str, deps: Deps) -> Folder:
    """Run every check on one folder, stopping at the first that fails; returns the Folder with its results."""
    try:
        folder = resolve_folder(path, deps)
    except CheckFailed as exc:
        bad = Folder(os.path.normpath(path), "", {}, os.path.basename(path), "", [], "")
        bad.results.append(("place", False, str(exc)))
        return bad
    folder.bytes = cw.folder_bytes(folder.path)
    folder.results.append(("place", True, f"Turn {folder.turn.get('id')} of {folder.batch_id}, done; Shelf copy {folder.shelf_path}."))
    for key, gate in GATES.items():
        try:
            folder.results.append((key, True, gate(folder, deps)))
        except CheckFailed as exc:
            folder.results.append((key, False, str(exc)))
            break
        except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError) as exc:
            folder.results.append((key, False, f"The check could not run: {exc}."))
            break
    return folder


def log_row(f: Folder, initials: str, freed: int) -> dict:
    """The processing_log row for one removal, over clean_workbench.PROCESSING_LOG_COLUMNS."""
    return {
        "timestamp": datetime.now(AST).isoformat(timespec="seconds"), "module": cw.LOG_MODULE,
        "origin": cw.LOG_ORIGIN, "purpose": f"clear finished Workbench folder by {initials}: {', '.join(f.readable_ids)}",
        "status": cw.LOG_STATUS, "duration_s": "", "source_uri": f.path, "destination_uri": f.shelf_path,
        "notes": f"removed {freed} bytes after every check passed: " + " | ".join(line for _k, _ok, line in f.results),
    }


def remove(f: Folder, deps: Deps, initials: str) -> int:
    """Remove one folder that passed, through clean_workbench.delete_folder; returns the bytes freed."""
    result = cw.delete_folder(f.path, [deps.workbench_root], deps.is_live, deps.rmtree,
                              exclude_roots=deps.excluded_roots)
    deps.append_log(log_row(f, initials, result["bytes"]))
    return result["bytes"]


def targets(args_targets: list[str], workbench_root: str) -> list[str]:
    """Transect folder paths for the batch ids and folder paths given on the command line."""
    out = []
    for item in args_targets:
        if BATCH_NAME.match(item):
            found = sorted(p for p in glob.glob(os.path.join(workbench_root, item, "turn*", "*_3D"))
                           if os.path.isdir(p) and not os.path.islink(p))
            if not found:
                raise SystemExit(f"{item} holds no transect folder under {workbench_root}.")
            out += found
        else:
            out.append(item)
    return out


def report(folder: Folder) -> None:
    """Print one folder's verdict, one line per check."""
    verdict = "PASSES, can be cleared" if folder.passed else "KEPT"
    print(f"\n{folder.path}  ({folder.bytes / BYTES_PER_GB:,.1f} GB): {verdict}")
    labels = dict(CHECKS)
    for key, ok, line in folder.results:
        print(f"  [{'ok' if ok else 'NO'}] {labels[key]}: {line}")


# ---- real readers --------------------------------------------------------

def load_json(path: Path) -> dict:
    """One JSON record; raises SystemExit naming the file when it cannot be read."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Could not read {path}: {exc}") from exc


def load_records(folder: Path, prefix: str) -> list[dict]:
    """Every manual edit job or upload record in `folder`, skipping backups and sync conflict copies."""
    out = []
    for path in sorted(folder.glob(f"{prefix}-*.json")):
        if ".pre-" in path.name or "Conflict" in path.name:
            continue
        out.append(load_json(path))
    return out


def ssh_runner(host: str, user: str, key: str) -> Callable[[str], tuple]:
    """A function that runs one shell command on the NAS and returns (rc, stdout, stderr)."""
    base = ["ssh", "-i", key, "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", f"{user}@{host}"]

    def run(command: str, timeout: int = REMOTE_TIMEOUT_S) -> tuple:
        p = subprocess.run(base + [command], capture_output=True, text=True, errors="replace", timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    return run


def nas_listing_fn(run: Callable) -> Callable[[str], dict]:
    """A reader of {relative path: (bytes, mtime second)} for one NAS folder, files only, one level deep or more."""
    def listing(path: str) -> dict:
        rc, out, err = run(f"find {shlex.quote(path)} -type f -printf '%P\\t%s\\t%T@\\n'")
        if rc != 0:
            raise OSError(f"listing {path} on the NAS failed: {err.strip()[:200]}")
        result = {}
        for line in out.splitlines():
            rel, size, stamp = line.rsplit("\t", 2)
            result[rel] = (int(size), int(stamp.split(".")[0]))
        return result
    return listing


def nas_sizes_fn(run: Callable) -> Callable[[list], dict]:
    """A reader of {path: bytes} for NAS files; a missing file is absent from the result."""
    def sizes(paths: list) -> dict:
        if not paths:
            return {}
        _rc, out, _err = run("stat -c '%s\t%n' " + " ".join(shlex.quote(p) for p in paths))
        result = {}
        for line in out.splitlines():
            size, name = line.split("\t", 1)
            result[name] = int(size)
        return result
    return sizes


def fresh_checksum_fn(host: str, user: str, key: str) -> Callable[[str, str], tuple]:
    """A full checksum comparison of a local folder with a NAS folder, as a dry run at idle disk priority."""
    def compare(local_dir: str, remote_dir: str) -> tuple:
        rsh = f"ssh -i {shlex.quote(key)} -o BatchMode=yes -o ConnectTimeout=20"
        cmd = ["ionice", "-c3", "nice", "-n", "19", "rsync", "-a", "--checksum", "--dry-run", "--itemize-changes",
               "-e", rsh, local_dir, f"{user}@{host}:{remote_dir}"]
        p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=CHECKSUM_TIMEOUT_S)
        lines = [ln for ln in p.stdout.splitlines() if ln.strip() and not ln.startswith(".d")]
        if p.returncode != 0:
            lines.append(f"rsync exit {p.returncode}: {p.stderr.strip()[:200]}")
        return p.returncode == 0 and not lines, lines
    return compare


def processes_inside(path: str) -> list[str]:
    """'pid name' for every process whose working folder, command line or open file lies inside `path`."""
    hits = []
    for proc in glob.glob("/proc/[0-9]*"):
        try:
            links = [os.readlink(f"{proc}/cwd")] + [os.readlink(fd) for fd in glob.glob(f"{proc}/fd/*")]
            args = Path(f"{proc}/cmdline").read_bytes().split(b"\0")
            name = Path(f"{proc}/comm").read_text().strip()
        except OSError:
            continue
        words = links + [a.decode("utf-8", "replace") for a in args if a]
        if any(w.startswith("/") and inside(w, path) for w in words):
            hits.append(f"{os.path.basename(proc)} {name}")
    return hits


def real_deps(fresh: bool) -> Deps:
    """Deps wired to this machine: nas.yaml, the driver's batch records, the registry and the NAS over ssh."""
    import yaml  # third party; imported here so the tests run without it
    try:
        cfg = yaml.safe_load(NAS_YAML.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise SystemExit(f"Could not read {NAS_YAML}: {exc}") from exc
    sys.path.insert(0, str(REGISTRY_LIB_DIR))
    import registry  # the TCRMP 3D registry library, read under its own lock
    defaults = cfg["defaults"]
    root = defaults["workbench_root"]
    run = ssh_runner(cfg["host"], cfg["user"], cfg["key"])
    current = RUNS_DIR / "current"
    running = current.read_text(encoding="utf-8").strip() if current.exists() else ""
    excluded = {"the Edit bench": os.path.join(root, "editbench"), "the Voyager 2 stage": defaults["voyager2_stage_root"],
                "the VIGIL stage": defaults["vigil_stage_root"], "the in-flight transfer ledger": cfg["inflight_dir"]}
    return Deps(
        workbench_root=root, excluded_roots=excluded, nas_host=cfg["host"],
        source_roots=list(cfg["source_roots"]) + [cfg["merged_root"]], running_batch=running,
        rows=registry.load(), jobs=load_records(JOBS_DIR, "ME"), uploads=load_records(UPLOADS_DIR, "UP"),
        load_batch=lambda batch_id: load_json(RUNS_DIR / batch_id / "batch.json"),
        nas_listing=nas_listing_fn(run), nas_sizes=nas_sizes_fn(run), is_live=registry.run_is_live,
        processes_inside=processes_inside,
        fresh_checksum=fresh_checksum_fn(cfg["host"], cfg["user"], cfg["key"]) if fresh else None,
        rmtree=__import__("shutil").rmtree,
        append_log=lambda row: cw.append_processing_log(row, str(PROCESSING_LOG)),
    )


def parse_args(argv: list[str]) -> argparse.Namespace:
    """The command line: targets, --yes, --initials, --fresh-checksum."""
    p = argparse.ArgumentParser(description=__doc__.split("Inputs:")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("targets", nargs="+", help="batch ids (batch_YYYYMMDD-HHMMSS) or transect folder paths")
    p.add_argument("--yes", action="store_true", help="remove every folder that passes; without it nothing is removed")
    p.add_argument("--initials", default="", help="two to four capital letters, required with --yes")
    p.add_argument("--fresh-checksum", action="store_true", help="also reread every frame on both sides (hours per batch)")
    args = p.parse_args(argv)
    args.initials = args.initials.strip().upper()
    if args.yes and not INITIALS.match(args.initials):
        p.error("--yes needs --initials, two to four letters")
    return args


def run(args: argparse.Namespace, deps: Deps) -> int:
    """Check every target, remove the passing ones when asked; returns the exit code."""
    folders = [check(path, deps) for path in targets(args.targets, deps.workbench_root)]
    for folder in folders:
        report(folder)
    passing = [f for f in folders if f.passed]
    print(f"\nStep 1 complete: {len(passing)} of {len(folders)} folders pass, "
          f"{sum(f.bytes for f in passing) / BYTES_PER_GB:,.1f} GB.")
    if not args.yes:
        print("Dry run: nothing was removed.")
        return 0
    failed, freed = 0, 0
    for folder in passing:
        again = check(folder.path, deps)
        if not again.passed:
            print(f"Kept {folder.path}: a check failed on the second pass.")
            report(again)
            continue
        try:
            freed += remove(again, deps, args.initials)
            print(f"Removed {again.path}")
        except (OSError, ValueError) as exc:
            failed += 1
            print(f"Could not remove {again.path}: {exc}")
    print(f"Step 2 complete: {freed / BYTES_PER_GB:,.1f} GB freed, {failed} removals failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    parsed = parse_args(sys.argv[1:])
    sys.exit(run(parsed, real_deps(parsed.fresh_checksum)))
