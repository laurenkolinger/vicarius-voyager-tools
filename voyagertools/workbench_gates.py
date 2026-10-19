#!/usr/bin/env python3
"""
Module: voyagertools/workbench_gates.py
Purpose: The checks that decide whether a finished Voyager 1 transect folder
         may be cleared from the Workbench (the driver's local processing
         folder), and the guarded removal that acts only on a verdict whose
         checks all passed. A folder goes only when every check passes, in
         this order: it sits in a finished batch on the Workbench, nothing is
         using it, nothing points into it, its manual edit was uploaded and
         verified, its source footage is on the NAS, and its frames are on the
         Shelf. The pre-edit model inside the folder goes with it; the Shelf
         holds the edited one. The command line script
         scripts/clear_finished_workbench.py and the Atlas control panel share
         this one implementation.
Inputs:  a Deps kit (paths, registry rows, manual edit job and upload records,
         readers of the driver's batch records and of the NAS, liveness
         probes), built for this machine by real_deps(), and the folder path.
Outputs: verdict dicts (check_folder), the batch listing (list_batches), and
         a removal result plus one processing_log row (clear_folder). Nothing
         is written to the NAS; the only removal is the one transect folder a
         passing, fresh, unchanged verdict names.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import clean_workbench as cw

CHECK_ORDER = ("place", "in_use", "pointers", "manual_edit", "footage", "frames")
CHECK_LABELS = {"place": "Place", "in_use": "Not in use", "pointers": "Nothing points in",
                "manual_edit": "Manual edit uploaded", "footage": "Footage on the NAS", "frames": "Frames checksum"}
VERDICT_MAX_AGE_S = 6 * 3600

AST = timezone(timedelta(hours=-4))
STAMP_FORMAT = "%Y-%m-%d %H:%M:%S AST"
DEPOSIT_STAMP_FORMAT = "%Y-%m-%d %H:%M AST"
BATCH_NAME = re.compile(r"^batch_\d{8}-\d{6}\Z")
TURN_NAME = re.compile(r"^turn(\d{3})\Z")
INITIALS = re.compile(r"^[A-Z]{2,4}\Z")
# A deposit time is written to the minute, so a frame written in that same
# minute is still older than the checksum match that covered it.
DEPOSIT_STAMP_SLACK_S = 60
NS_PER_S = 10 ** 9
BYTES_PER_GB = 1e9
REMOTE_TIMEOUT_S = 900
SIZE_STAT_CHUNK = 100
CHECKSUM_CHUNK_FILES = 200
CHECKSUM_CHUNK_TIMEOUT_S = 3 * 3600
CHECKSUM_POLL_S = 1.0
SSH_CONNECT_TIMEOUT_S = 20
PROBLEM_LINES_KEPT = 20
METASHAPE_LOCK = "lock"
PROCESSING_LOCK = ".processing.lock"
FILES_SUFFIX = ".files"
LOCATION_COLUMNS = ("video_location", "processing_location", "output_location")
RECORD_SKIP_MARKERS = (".pre-", "Conflict")
UNREADABLE_KEY = "_unreadable"

VICARIUS_ROOT = Path(os.environ.get("VICARIUS_ROOT") or "/mnt/rip/vicarius_drive/vicarius")
DRIVER_CLONE = VICARIUS_ROOT / "modules" / "driver" / "github_repo"
NAS_YAML = DRIVER_CLONE / "config" / "nas.yaml"
RUNS_DIR = DRIVER_CLONE / "runs"
REGISTRY_LIB_DIR = VICARIUS_ROOT / "_METADATA" / "3d"
JOBS_DIR = REGISTRY_LIB_DIR / "manual_edit" / "jobs"
UPLOADS_DIR = REGISTRY_LIB_DIR / "manual_edit" / "uploads"
PROCESSING_LOG = VICARIUS_ROOT / "_METADATA" / "logs" / "processing_log.csv"


class CheckFailed(Exception):
    """One check did not pass; the message is the sentence shown for it."""


@dataclass
class Deps:
    """Everything the checks read, injectable for tests.

    fresh_checksum(local_dir, remote_dir, progress, cancel) -> (clean, problems)
    rereads every frame on both sides; None skips that step. clock() returns
    epoch seconds.
    """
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
    fresh_checksum: Callable[..., tuple] | None = None
    rmtree: Callable[[str], None] | None = None
    append_log: Callable[[dict], None] | None = None
    clock: Callable[[], float] = time.time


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
    fingerprint: str = ""
    results: list = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """True when every check ran and passed."""
        return len(self.results) == len(CHECK_ORDER) and all(ok is True for _key, ok, _line in self.results)


# ---- small helpers ------------------------------------------------------------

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
        return datetime.strptime(str(stamp), DEPOSIT_STAMP_FORMAT).replace(tzinfo=AST).timestamp()
    except ValueError as exc:
        raise CheckFailed(f"The time {stamp!r} in the batch record does not parse.") from exc


def folder_fingerprint(path: str) -> str:
    """sha256 over the folder's stat walk: 'relpath|size|mtime_ns' for every file and link, lock files left out.

    The processing lock and Metashape's project lock change while a run is
    live and are control files, so they do not count as a change.
    """
    digest = hashlib.sha256()
    for root, dirs, files in os.walk(path):
        dirs.sort()
        for name in sorted(files + [d for d in dirs if os.path.islink(os.path.join(root, d))]):
            if name == PROCESSING_LOCK or (name == METASHAPE_LOCK and root.endswith(FILES_SUFFIX)):
                continue
            full = os.path.join(root, name)
            try:
                st = os.lstat(full)
                line = f"{os.path.relpath(full, path)}|{st.st_size}|{st.st_mtime_ns}\n"
            except OSError as exc:
                line = f"{os.path.relpath(full, path)}|unreadable|{exc.errno}\n"
            digest.update(line.encode("utf-8", "surrogateescape"))
    return digest.hexdigest()


def stamp_ast(epoch: float) -> str:
    """'YYYY-MM-DD HH:MM:SS AST' for an epoch time."""
    return datetime.fromtimestamp(epoch, AST).strftime(STAMP_FORMAT)


# ---- the checks ---------------------------------------------------------------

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
    try:
        batch = deps.load_batch(batch_id)
    except (OSError, ValueError) as exc:
        raise CheckFailed(f"The record of {batch_id} cannot be read: {exc}") from exc
    if not isinstance(batch, dict) or not isinstance(batch.get("turns"), list):
        raise CheckFailed(f"The record of {batch_id} holds no list of turns.")
    turn_id = int(TURN_NAME.match(turn_name).group(1))
    turn = next((t for t in batch["turns"] if isinstance(t, dict) and t.get("id") == turn_id), None)
    shelf = turn.get("shelf") if turn else None
    if not isinstance(shelf, dict) or name not in shelf:
        raise CheckFailed(f"The record of {batch_id} has no Shelf copy for {turn_name}/{name}.")
    if turn.get("status") != "done":
        raise CheckFailed(f"{turn_name} of {batch_id} is {turn.get('status')!r}, not done.")
    entry = _deposit_entry(turn, name)
    psx = [os.path.basename(p) for p in glob.glob(os.path.join(real, "*.psx"))]
    if len(psx) != 1:
        raise CheckFailed(f"{real} holds {len(psx)} project files; exactly one is expected.")
    if not entry.get("readable_ids"):
        raise CheckFailed(f"The record of {batch_id} names no timepoints for {name}.")
    return Folder(real, batch_id, turn, name, str(shelf[name]), list(entry["readable_ids"]), psx[0])


def _deposit_entry(turn: dict, name: str) -> dict:
    """The deposit-set entry of the turn whose processing folder is `name`, or {}."""
    for entry in turn.get("deposit_set") or []:
        if isinstance(entry, dict) and os.path.basename(str(entry.get("processing_location"))) == name:
            return entry
    return {}


def check_in_use(f: Folder, deps: Deps) -> str:
    """Pass when no run holds the folder's processing lock and no process works inside it."""
    if deps.is_live({"processing_location": f.path}):
        raise CheckFailed("A live run holds the folder's processing lock.")
    users = deps.processes_inside(f.path)
    if users:
        raise CheckFailed(f"Processes are using the folder: {', '.join(users[:5])}.")
    return "No run holds its lock and no process has it open."


def _unreadable_record(records: list) -> str:
    """The sentence for the first manual edit record that could not be read, or ''."""
    for record in records:
        if isinstance(record, dict) and record.get(UNREADABLE_KEY):
            return f"The manual edit record {record[UNREADABLE_KEY]} cannot be read: {record.get('error')}"
    return ""


def check_pointers(f: Folder, deps: Deps) -> str:
    """Pass when no registry row and no unfinished manual edit job points inside the folder."""
    for row in deps.rows:
        if not isinstance(row, dict):
            continue
        for column in LOCATION_COLUMNS:
            _host, where = cw.split_location(row.get(column))
            if where and inside(where, f.path):
                raise CheckFailed(f"The registry row {row.get('readable_id')} has its {column} inside the folder.")
    unreadable = _unreadable_record(deps.jobs)
    if unreadable:
        raise CheckFailed(unreadable)
    for job in deps.jobs:
        if not isinstance(job, dict) or job.get("phase") == "done":
            continue
        for row in job.get("rows") or []:
            if isinstance(row, dict) and row.get("local_path") and inside(str(row["local_path"]), f.path):
                raise CheckFailed(f"Manual edit job {job.get('job_id')} still uses a path inside the folder.")
    return "No registry row and no open manual edit job points into it."


def latest_project(f: Folder, deps: Deps) -> tuple[dict, dict]:
    """(job, project record) of the newest manual edit job that holds this psx; raises CheckFailed when none does."""
    found = [(str(j.get("created_at")), j) for j in deps.jobs
             if isinstance(j, dict) and isinstance(j.get("projects"), dict) and isinstance(j["projects"].get(f.psx), dict)]
    if not found:
        raise CheckFailed(f"No manual edit job holds {f.psx}.")
    job = max(found, key=lambda pair: pair[0])[1]
    return job, job["projects"][f.psx]


def verified_upload(f: Folder, job: dict, deps: Deps) -> dict:
    """The newest upload item that wrote this psx to this folder's Shelf path and passed its checksum check."""
    items = [i for u in deps.uploads if isinstance(u, dict) for i in u.get("items") or []
             if isinstance(i, dict) and i.get("job_id") == job.get("job_id") and i.get("psx") == f.psx]
    if not items:
        raise CheckFailed(f"No upload of {f.psx} from job {job.get('job_id')} is on record.")
    item = max(items, key=lambda i: str(i.get("finished_at") or i.get("started_at") or ""))
    if item.get("state") != "uploaded":
        raise CheckFailed(f"The upload of {f.psx} is {item.get('state')!r}, not finished.")
    verify = item.get("verify") if isinstance(item.get("verify"), dict) else {}
    if not (verify.get("passed") is True and verify.get("mode") == "strict"):
        raise CheckFailed(f"The upload of {f.psx} did not pass its checksum check.")
    if item.get("shelf_path") != f.shelf_path:
        raise CheckFailed(f"The upload of {f.psx} went to {item.get('shelf_path')}, not {f.shelf_path}.")
    return item


def check_shelf_unchanged(f: Folder, identity: dict, deps: Deps) -> None:
    """Raise CheckFailed unless the Shelf project still has the size, file count and time the upload recorded."""
    stem = f.psx[:-len(".psx")]
    listing = deps.nas_listing(f"{f.shelf_path}/{stem}{FILES_SUFFIX}")
    listing.pop(METASHAPE_LOCK, None)
    psx = deps.nas_listing(f.shelf_path).get(f.psx)
    count, total = len(listing), sum(size for size, _t in listing.values())
    if (count, total) != (identity.get("files_count"), identity.get("files_bytes")):
        raise CheckFailed(f"The Shelf project of {f.psx} changed after its upload ({count} files, {total} bytes).")
    if psx is None or psx != (identity.get("psx_size"), int(identity.get("psx_mtime_ns", 0)) // NS_PER_S):
        raise CheckFailed(f"The Shelf copy of {f.psx} is not the file the upload wrote.")


def check_manual_edit(f: Folder, deps: Deps) -> str:
    """Pass when the newest manual edit of this transect is done, uploaded, checksum-verified and still on the Shelf."""
    unreadable = _unreadable_record(deps.jobs) or _unreadable_record(deps.uploads)
    if unreadable:
        raise CheckFailed(unreadable)
    job, project = latest_project(f, deps)
    if project.get("state") != "done" or not project.get("uploaded_at"):
        raise CheckFailed(f"Manual edit of {f.psx} is {project.get('state')!r}, not uploaded.")
    item = verified_upload(f, job, deps)
    want = f"{deps.nas_host}:{f.shelf_path}"
    by_id = {r.get("readable_id"): r for r in deps.rows if isinstance(r, dict)}
    for rid in f.readable_ids:
        row = by_id.get(rid) or {}
        if row.get("manual_edit_status") != "done" or row.get("processing_location") != want:
            raise CheckFailed(f"The registry row {rid} is not marked done on the Shelf copy.")
    check_shelf_unchanged(f, project.get("uploaded_identity") or {}, deps)
    return (f"Job {job.get('job_id')} uploaded it {str(project['uploaded_at'])[:16].replace('T', ' ')} AST; "
            f"the checksum check passed {item['verify'].get('checked_at')}; the Shelf copy is unchanged.")


def footage_paths(f: Folder, deps: Deps) -> list[str]:
    """Every source video part of the folder's timepoints, as NAS paths; raises CheckFailed for one off the NAS."""
    by_id = {r.get("readable_id"): r for r in deps.rows if isinstance(r, dict)}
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


def check_frames(f: Folder, deps: Deps, progress=None, cancel=None) -> tuple[bool | None, str]:
    """(passed, sentence): every frame is on the Shelf by name, size and time, covered by the deposit checksum and unchanged since.

    With deps.fresh_checksum set, every frame is also reread on both sides,
    reporting progress(fraction, sentence); when cancel() turns true that
    step stops and passed is None. Raises CheckFailed for a failure.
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
    if not deps.fresh_checksum:
        return True, line
    clean, problems = deps.fresh_checksum(os.path.join(f.path, "frames") + "/", f"{f.shelf_path}/frames/",
                                          progress, cancel)
    if cancel and cancel():
        return None, line + " The fresh checksum of every frame was stopped before it finished."
    if not clean:
        raise CheckFailed(f"A fresh checksum found differences: {'; '.join(str(p) for p in problems[:3])}.")
    return True, line + " A fresh checksum of every frame matched too."


GATES = {"in_use": check_in_use, "pointers": check_pointers, "manual_edit": check_manual_edit,
         "footage": check_footage}
CHECK_ERRORS = (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError, AttributeError, IndexError)


def run_checks(path: str, deps: Deps, progress=None, cancel=None) -> Folder:
    """Run every check on one folder in CHECK_ORDER, stopping at the first that does not pass.

    The Folder's results hold one (key, passed, sentence) per check that ran;
    check_folder pads the rest. passed is True, False, or None for a stopped run.
    """
    try:
        folder = resolve_folder(path, deps)
    except CheckFailed as exc:
        bad = Folder(os.path.normpath(path) if isinstance(path, str) else "", "", {},
                     os.path.basename(path) if isinstance(path, str) else "", "", [], "")
        bad.results.append(("place", False, str(exc)))
        return bad
    folder.fingerprint = folder_fingerprint(folder.path)
    folder.bytes = cw.folder_bytes(folder.path)
    folder.results.append(("place", True, f"Turn {folder.turn.get('id')} of {folder.batch_id}, done; Shelf copy {folder.shelf_path}."))
    for key in CHECK_ORDER[1:]:
        try:
            if key == "frames":
                ok, line = check_frames(folder, deps, progress, cancel)
            else:
                ok, line = True, GATES[key](folder, deps)
        except CheckFailed as exc:
            ok, line = False, str(exc)
        except CHECK_ERRORS as exc:
            ok, line = False, f"The check could not run: {exc}."
        folder.results.append((key, ok, line))
        if ok is not True:
            break
    if folder.results[-1][0] == "frames" and folder.results[-1][1] is True \
            and folder_fingerprint(folder.path) != folder.fingerprint:
        folder.results[-1] = ("frames", False, "The folder changed while it was being checked; check it again.")
    return folder


def check_folder(path, deps: Deps, progress=None, cancel=None) -> dict:
    """The verdict for one transect folder; never raises for a bad path (the Place check says why).

    Parameters:
        path: the transect folder, <workbench>/batch_*/turnNNN/<SITE>_T<N>_3D.
        deps: the Deps kit.
        progress: optional progress(fraction 0..1, sentence), called during the frames checksum.
        cancel: optional cancel() -> True; stops the frames checksum (frames then passed None).

    Returns:
        {"path", "folder", "transect", "bytes", "shelf_path", "batch_id", "checked_at", "checked_at_epoch",
         "passed", "fingerprint", "checks": [{"key", "label", "passed", "sentence"}] one per CHECK_ORDER item}.
    """
    folder = run_checks(path, deps, progress, cancel)
    checks = [{"key": k, "label": CHECK_LABELS[k], "passed": ok, "sentence": line} for k, ok, line in folder.results]
    stopper = next((c["label"] for c in checks if c["passed"] is not True), "")
    for key in CHECK_ORDER[len(checks):]:
        checks.append({"key": key, "label": CHECK_LABELS[key], "passed": None,
                       "sentence": f"Not checked: {stopper} did not pass."})
    now = float(deps.clock())
    return {"path": folder.path, "folder": folder.name, "transect": folder.name.removesuffix("_3D"),
            "bytes": folder.bytes, "shelf_path": folder.shelf_path, "batch_id": folder.batch_id,
            "checked_at": stamp_ast(now), "checked_at_epoch": now, "passed": folder.passed,
            "fingerprint": folder.fingerprint, "checks": checks}


# ---- listing -------------------------------------------------------------------

def list_batches(deps: Deps) -> list[dict]:
    """Every batch under the Workbench that still holds a transect folder, newest first, the running one flagged.

    Returns:
        [{"batch_id", "running", "status", "run_id", "turns": [{"turn", "turn_id", "turn_status",
          "folders": [{"path", "folder", "transect", "readable_ids", "shelf_path", "bytes"}]}]}];
        a batch whose record cannot be read is still listed, with an empty status and no Shelf paths.
    """
    root = os.path.realpath(deps.workbench_root)
    out = []
    for batch_dir in sorted(glob.glob(os.path.join(root, "batch_*")), reverse=True):
        batch_id = os.path.basename(batch_dir)
        if not BATCH_NAME.match(batch_id) or os.path.islink(batch_dir) or not os.path.isdir(batch_dir):
            continue
        record = _batch_record(batch_id, deps)
        turns = _listed_turns(batch_dir, record)
        if turns:
            out.append({"batch_id": batch_id, "running": batch_id == deps.running_batch,
                        "status": str(record.get("status") or ""), "run_id": str(record.get("run_id") or ""),
                        "turns": turns})
    return out


def _batch_record(batch_id: str, deps: Deps) -> dict:
    """The driver's record of a batch, or {} when it cannot be read."""
    try:
        record = deps.load_batch(batch_id)
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def _listed_turns(batch_dir: str, record: dict) -> list[dict]:
    """The turn folders of a batch that hold transect folders, with the record's view of each."""
    by_id = {t.get("id"): t for t in record.get("turns") or [] if isinstance(t, dict)}
    turns = []
    for turn_dir in sorted(glob.glob(os.path.join(batch_dir, "turn*"))):
        match = TURN_NAME.match(os.path.basename(turn_dir))
        if not match or os.path.islink(turn_dir) or not os.path.isdir(turn_dir):
            continue
        turn_id = int(match.group(1))
        turn = by_id.get(turn_id) or {}
        folders = _listed_folders(turn_dir, turn)
        if folders:
            turns.append({"turn": match.group(0), "turn_id": turn_id, "turn_status": str(turn.get("status") or ""),
                          "folders": folders})
    return turns


def _listed_folders(turn_dir: str, turn: dict) -> list[dict]:
    """The real transect folders directly inside one turn folder."""
    shelf = turn.get("shelf") if isinstance(turn.get("shelf"), dict) else {}
    out = []
    for path in sorted(glob.glob(os.path.join(turn_dir, "*_3D"))):
        name = os.path.basename(path)
        if os.path.islink(path) or not os.path.isdir(path) or not cw.PROCESSING_FOLDER_NAME.match(name):
            continue
        out.append({"path": path, "folder": name, "transect": name.removesuffix("_3D"),
                    "readable_ids": list(_deposit_entry(turn, name).get("readable_ids") or []),
                    "shelf_path": str(shelf.get(name) or ""), "bytes": cw.folder_bytes(path)})
    return out


# ---- clearing ------------------------------------------------------------------

def log_row(f: Folder, initials: str, freed: int) -> dict:
    """The processing_log row for one removal, over clean_workbench.PROCESSING_LOG_COLUMNS."""
    return {
        "timestamp": datetime.now(AST).isoformat(timespec="seconds"), "module": cw.LOG_MODULE,
        "origin": cw.LOG_ORIGIN, "purpose": f"clear finished Workbench folder by {initials}: {', '.join(f.readable_ids)}",
        "status": cw.LOG_STATUS, "duration_s": "", "source_uri": f.path, "destination_uri": f.shelf_path,
        "notes": f"removed {freed} bytes after every check passed: " + " | ".join(line for _k, _ok, line in f.results),
    }


def _stale_reason(verdict, deps: Deps, initials) -> str:
    """The sentence that stops a clear before any recheck, or '' when the verdict is fit to act on."""
    if not isinstance(verdict, dict) or not isinstance(verdict.get("path"), str):
        return "No check result was given."
    if not isinstance(initials, str) or not INITIALS.match(initials):
        return "Initials must be two to four capital letters."
    checks = verdict.get("checks")
    by_key = {c.get("key"): c for c in checks if isinstance(c, dict)} if isinstance(checks, list) else {}
    failing = [k for k in CHECK_ORDER if (by_key.get(k) or {}).get("passed") is not True]
    if verdict.get("passed") is not True or failing:
        return "The check did not pass every item, so nothing was removed."
    epoch = verdict.get("checked_at_epoch")
    if isinstance(epoch, bool) or not isinstance(epoch, (int, float)):
        return "The check has no valid time, so nothing was removed."
    if not 0 <= float(deps.clock()) - epoch <= VERDICT_MAX_AGE_S:
        return "The check is older than six hours; run it again before clearing."
    if not isinstance(verdict.get("fingerprint"), str) or not verdict["fingerprint"]:
        return "The check carries no folder fingerprint, so nothing was removed."
    if deps.append_log is None:
        return "No processing log writer is set, so nothing was removed."
    return ""


def clear_folder(verdict, deps: Deps, initials) -> dict:
    """Remove one transect folder named by a passing verdict, after checking it again now.

    Refuses (removed False, a sentence in error) unless the verdict passed
    every item, is at most VERDICT_MAX_AGE_S old, every check except the fresh
    frames checksum passes again now, and the folder fingerprint is unchanged.
    Removes only that transect folder, never the turn folder around it, and
    appends one processing_log row.

    Returns:
        {"removed": bool, "path": str, "bytes": int, "error": str}.
    """
    result = {"removed": False, "path": str(verdict.get("path")) if isinstance(verdict, dict) else "",
              "bytes": 0, "error": ""}
    result["error"] = _stale_reason(verdict, deps, initials)
    if result["error"]:
        return result
    again = run_checks(verdict["path"], replace(deps, fresh_checksum=None))
    if not again.passed:
        key, _ok, line = next(r for r in again.results if r[1] is not True)
        result["error"] = f"{CHECK_LABELS[key]} no longer passes: {line}"
        return result
    if again.fingerprint != verdict["fingerprint"]:
        result["error"] = "The folder changed after it was checked; run the check again."
        return result
    result["path"] = again.path
    try:
        done = cw.delete_folder(again.path, [deps.workbench_root], deps.is_live, deps.rmtree or shutil.rmtree,
                                exclude_roots=deps.excluded_roots)
    except (OSError, ValueError) as exc:
        result["error"] = f"Could not remove {again.path}: {exc}"
        return result
    result.update({"removed": True, "bytes": done["bytes"]})
    try:
        deps.append_log(log_row(again, initials, done["bytes"]))
    except OSError as exc:
        result["error"] = f"The folder was removed but its processing log row could not be written: {exc}"
    return result


# ---- real readers --------------------------------------------------------------

def load_json(path: Path) -> dict:
    """One JSON record; raises ValueError naming the file when it cannot be read or is not an object."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path} cannot be read: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path} does not hold a JSON object")
    return data


def load_records(folder: Path, prefix: str) -> list[dict]:
    """Every manual edit job or upload record in `folder`, skipping backups and sync conflict copies.

    A record that cannot be read comes back as {UNREADABLE_KEY: path, "error": why} so the checks
    that depend on it fail with a sentence instead of silently ignoring it.
    """
    out = []
    for path in sorted(folder.glob(f"{prefix}-*.json")):
        if any(marker in path.name for marker in RECORD_SKIP_MARKERS):
            continue
        try:
            out.append(load_json(path))
        except ValueError as exc:
            out.append({UNREADABLE_KEY: str(path), "error": str(exc)})
    return out


def ssh_runner(host: str, user: str, key: str) -> Callable[..., tuple]:
    """A function that runs one shell command on the NAS and returns (rc, stdout, stderr)."""
    base = ["ssh", "-i", key, "-o", "BatchMode=yes", "-o", f"ConnectTimeout={SSH_CONNECT_TIMEOUT_S}", f"{user}@{host}"]

    def run(command: str, timeout: int = REMOTE_TIMEOUT_S) -> tuple:
        p = subprocess.run(base + [command], capture_output=True, text=True, errors="replace", timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    return run


def nas_listing_fn(run: Callable) -> Callable[[str], dict]:
    """A reader of {relative path: (bytes, mtime second)} for one NAS folder, files only, any depth."""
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
        result = {}
        for start in range(0, len(paths), SIZE_STAT_CHUNK):
            chunk = paths[start:start + SIZE_STAT_CHUNK]
            _rc, out, _err = run("stat -c '%s\t%n' " + " ".join(shlex.quote(p) for p in chunk))
            for line in out.splitlines():
                size, name = line.split("\t", 1)
                result[name] = int(size)
        return result
    return sizes


def _itemize_problems(stdout: str) -> list[str]:
    """The rsync --itemize-changes lines that mean a difference: any line that does not start with '.'.

    A '.' lead means nothing would be transferred (a folder, or attributes only).
    """
    return [ln.strip() for ln in stdout.splitlines() if ln.strip() and not ln.startswith(".")]


def _checksum_command(cfg_ssh: str, list_file: str, local_dir: str, target: str) -> list[str]:
    """The rsync argv for one chunk: archive, checksum, dry run only, itemized, at idle disk and cpu priority."""
    return ["ionice", "-c3", "nice", "-n", "19", "rsync", "-a", "--checksum", "--dry-run", "--itemize-changes",
            "--from0", f"--files-from={list_file}", "-e", cfg_ssh, local_dir, target]


def _kill_group(proc: subprocess.Popen) -> None:
    """Kill rsync and the ssh it started (its own process group), then reap it."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        proc.kill()
    proc.communicate()


def _run_chunk(command: list[str], cancel) -> tuple[bool, list[str]]:
    """Run one rsync chunk, polling `cancel`; (clean, problem lines), clean False with a line when stopped or timed out."""
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
                            start_new_session=True)
    deadline = time.monotonic() + CHECKSUM_CHUNK_TIMEOUT_S
    while True:
        try:
            out, err = proc.communicate(timeout=CHECKSUM_POLL_S)
            break
        except subprocess.TimeoutExpired:
            if (cancel and cancel()) or time.monotonic() > deadline:
                _kill_group(proc)
                return False, ["the comparison was stopped before it finished"]
    lines = _itemize_problems(out)
    if proc.returncode != 0:
        lines.append(f"rsync exit {proc.returncode}: {err.strip()[:200]}")
    return proc.returncode == 0 and not lines, lines


def fresh_checksum_fn(host: str, user: str, key: str) -> Callable[..., tuple]:
    """A full checksum comparison of a local folder with a NAS folder, in chunks of CHECKSUM_CHUNK_FILES files.

    Each chunk is an rsync dry run (--checksum --dry-run, never a transfer), so
    progress(fraction, sentence) is real; it stops between chunks and inside
    one when cancel() turns true.
    """
    rsh = f"ssh -i {shlex.quote(key)} -o BatchMode=yes -o ConnectTimeout={SSH_CONNECT_TIMEOUT_S}"

    def compare(local_dir: str, remote_dir: str, progress=None, cancel=None) -> tuple:
        files = sorted(os.path.relpath(os.path.join(r, n), local_dir)
                       for r, _d, names in os.walk(local_dir) for n in names)
        sizes = {rel: os.lstat(os.path.join(local_dir, rel)).st_size for rel in files}
        total_bytes = sum(sizes.values()) or 1
        done_bytes, problems = 0, []
        for start in range(0, len(files), CHECKSUM_CHUNK_FILES):
            chunk = files[start:start + CHECKSUM_CHUNK_FILES]
            if cancel and cancel():
                return False, ["the comparison was stopped before it finished"]
            with tempfile.NamedTemporaryFile("wb", suffix=".files-from", delete=False) as fh:
                fh.write(b"".join(p.encode("utf-8", "surrogateescape") + b"\0" for p in chunk))
            try:
                clean, lines = _run_chunk(_checksum_command(rsh, fh.name, local_dir, f"{user}@{host}:{remote_dir}"), cancel)
            finally:
                os.unlink(fh.name)
            problems += lines
            if not clean:
                return False, problems[:PROBLEM_LINES_KEPT]
            done_bytes += sum(sizes[p] for p in chunk)
            if progress:
                progress(done_bytes / total_bytes,
                         f"Checked {min(start + len(chunk), len(files)):,} of {len(files):,} frames "
                         f"({done_bytes / BYTES_PER_GB:,.1f} of {total_bytes / BYTES_PER_GB:,.1f} GB) against the Shelf.")
        return True, []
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


def real_deps(fresh: bool = True) -> Deps:
    """Deps wired to this machine: nas.yaml, the driver's batch records, the registry and the NAS over ssh.

    Parameters:
        fresh: True wires the full frame checksum (check_folder runs it after the name, size and
            time comparison); False leaves it out, as the command line does without --fresh-checksum.

    Raises:
        RuntimeError: when nas.yaml or the registry cannot be read (names the file).
    """
    import yaml  # third party; imported here so the tests run without it
    try:
        cfg = yaml.safe_load(NAS_YAML.read_text(encoding="utf-8"))
        defaults = cfg["defaults"]
        root = defaults["workbench_root"]
    except (OSError, yaml.YAMLError, KeyError, TypeError) as exc:
        raise RuntimeError(f"Could not read the driver's NAS settings {NAS_YAML}: {exc}") from exc
    sys.path.insert(0, str(REGISTRY_LIB_DIR))
    import registry  # the TCRMP 3D registry library, read under its own lock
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
        rmtree=shutil.rmtree,
        append_log=lambda row: cw.append_processing_log(row, str(PROCESSING_LOG)),
    )


__all__ = [
    "CHECK_ORDER", "CHECK_LABELS", "VERDICT_MAX_AGE_S", "Deps", "real_deps", "list_batches", "check_folder",
    "clear_folder", "folder_fingerprint",
]
