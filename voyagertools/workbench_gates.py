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
         Shelf. A build of a batch on the new places (layout_version 2) is
         placed instead by the path library and its batch record
         (clean_workbench.turn_for_folder and anchored_new_build), and its
         frames are compared with the working copy the copies index gives. The pre-edit model inside the folder goes with it; the Shelf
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
# Complete phrases: the Atlas control panel shows these exactly.
CHECK_LABELS = {"place": "In a finished batch", "in_use": "Not in use", "pointers": "No links into it",
                "manual_edit": "Edit uploaded and verified", "footage": "Footage on the NAS",
                "frames": "Frames match the Shelf"}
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
PSX_SUFFIX = ".psx"
FRAMES_FOLDER = "frames"
# Voyager 1 rebuilds this Python environment on demand; it holds no survey data, so it is never compared.
VENV_FOLDER = ".venv"
LOG_STATUS_PARTIAL = "partial"
LANE_VOYAGER1 = "voyager1"
BATCH_STATUS_RUNNING = "running"
SSH_ALIVE_INTERVAL_S = 30
SSH_ALIVE_MAX_MISSES = 6
RSYNC_IO_TIMEOUT_S = 600
NS_DIGITS = 9
STAT_OK_RETURN_CODES = (0, 1)
SSH_FAILED_RETURN_CODE = 255
LOCATION_COLUMNS = ("video_location", "processing_location", "output_location")
RECORD_SKIP_MARKERS = (".pre-", "Conflict")
UNREADABLE_KEY = "_unreadable"
COPY_WORDS_OLD, COPY_WORDS_NEW = "the Shelf", "the working copy"
COPY_LABEL_OLD, COPY_LABEL_NEW = "Shelf", "working"
VOYAGER1_STAGE = "voyager1"   # layout3d.LOCAL_STAGES: the stage a Voyager 1 build of the new places sits in

VICARIUS_ROOT = Path(os.environ.get("VICARIUS_ROOT") or "/mnt/rip/vicarius_drive/vicarius")
DRIVER_CLONE = VICARIUS_ROOT / "modules" / "driver" / "github_repo"
NAS_YAML = DRIVER_CLONE / "config" / "nas.yaml"
RUNS_DIR = DRIVER_CLONE / "runs"
MANUAL_EDIT_DIR = VICARIUS_ROOT / "_METADATA" / "3d" / "manual_edit"
MANUAL_EDIT_SETTINGS = MANUAL_EDIT_DIR / "settings.json"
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
    epoch seconds. nas_project(shelf_path, psx) -> the Shelf project's
    identity {"psx_size", "psx_mtime_ns", "files_count", "files_bytes",
    "files_digest"}. processes_inside(path) -> (hits, unreadable_count).
    layout and places: the path library and the 3D places settings (places
    None when they could not be read, with places_error saying why);
    list_batch_records() -> every driver batch record; copies: the current
    working copy lines of the copies index. A build on the new places is
    checked only when all of them are given.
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
    nas_project: Callable[[str, str], dict]
    is_live: Callable[[dict], bool]
    processes_inside: Callable[[str], tuple]
    fresh_checksum: Callable[..., tuple] | None = None
    rmtree: Callable[[str], None] | None = None
    append_log: Callable[[dict], None] | None = None
    clock: Callable[[], float] = time.time
    layout: object = None
    places: object = None
    places_error: str = ""
    list_batch_records: Callable[[], list] | None = None
    copies: list = field(default_factory=list)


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
    layout_version: int = cw.LAYOUT_OLD_PLACES

    @property
    def copy_words(self) -> str:
        """"the Shelf" for a build on the old places, "the working copy" for one on the new places."""
        return COPY_WORDS_NEW if self.layout_version == cw.LAYOUT_NEW_PLACES else COPY_WORDS_OLD

    @property
    def copy_label(self) -> str:
        """"Shelf" or "working": the word before "copy" in a sentence."""
        return COPY_LABEL_NEW if self.layout_version == cw.LAYOUT_NEW_PLACES else COPY_LABEL_OLD

    @property
    def passed(self) -> bool:
        """True when every check ran and passed."""
        return len(self.results) == len(CHECK_ORDER) and all(ok is True for _key, ok, _line in self.results)


# ---- small helpers ------------------------------------------------------------

def inside(path: str, root: str) -> bool:
    """True when `path` is `root` or lies under it."""
    path, root = os.path.normpath(path), os.path.normpath(root)
    return path == root or path.startswith(root.rstrip("/") + "/")


def raise_walk_error(exc: OSError) -> None:
    """os.walk onerror handler: stop with a sentence naming the folder that could not be read."""
    raise OSError(f"The folder {exc.filename} cannot be read: {exc.strerror or exc}")


def local_listing(folder: str) -> dict:
    """{relative path: (bytes, mtime second)} for every regular file under `folder`.

    Raises:
        OSError: naming the folder, when any folder under `folder` cannot be read.
    """
    out = {}
    for root, _dirs, files in os.walk(folder, onerror=raise_walk_error):
        for name in files:
            full = os.path.join(root, name)
            st = os.lstat(full)
            if not os.path.islink(full):
                out[os.path.relpath(full, folder)] = (st.st_size, int(st.st_mtime))
    return out


def local_other_files(f: "Folder") -> dict:
    """{relative path: (bytes, mtime second)} for the folder's files outside frames/ and the project bundle.

    Left out: frames/ (compared on its own), the project file and its .files
    bundle (compared by the manual edit check), the processing lock, and
    the .venv environment (rebuilt by Voyager 1, not data).
    """
    stem = f.psx[:-len(PSX_SUFFIX)]
    skipped_dirs = {FRAMES_FOLDER, stem + FILES_SUFFIX, VENV_FOLDER}
    skipped_files = {f.psx, PROCESSING_LOCK}
    out = {}
    for root, dirs, files in os.walk(f.path, onerror=raise_walk_error):
        if root == f.path:
            dirs[:] = [d for d in dirs if d not in skipped_dirs]
            files = [n for n in files if n not in skipped_files]
        for name in files:
            full = os.path.join(root, name)
            st = os.lstat(full)
            if not os.path.islink(full):
                out[os.path.relpath(full, f.path)] = (st.st_size, int(st.st_mtime))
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

    Raises:
        OSError: naming the folder, when a folder under `path` cannot be read.
    """
    digest = hashlib.sha256()
    for root, dirs, files in os.walk(path, onerror=raise_walk_error):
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

def _new_places_stage(deps: Deps) -> str | None:
    """The Voyager 1 stage folder of the new places, from the places settings, or None when they are not given."""
    if deps.layout is None or deps.places is None:
        return None
    try:
        return os.path.normpath(deps.layout.local_stage_folder(deps.places, VOYAGER1_STAGE).path)
    except (ValueError, TypeError) as exc:
        raise CheckFailed(f"The places settings give no Voyager 1 stage folder: {exc}") from exc


def _held(deps: Deps) -> str:
    """The hold sentence while a batch record cannot be read or does not have the shape; '' otherwise.

    Raises:
        CheckFailed: the batch records cannot be listed at all.
    """
    if not deps.list_batch_records:
        return ""
    try:
        _records, unreadable = cw.split_batch_records(deps.list_batch_records())
    except (OSError, ValueError) as exc:
        raise CheckFailed(f"The driver's batch records could not be read: {exc}") from exc
    return cw.hold_sentence(unreadable)


def _resolve_new_build(path: str, deps: Deps) -> Folder:
    """The Folder of a build on the new places: its own batch and turn, its folder anchored, its working copy indexed."""
    try:
        batches = deps.list_batch_records() if deps.list_batch_records else []
        batch, turn = cw.turn_for_folder(deps.layout, deps.places, path, batches)
        real = cw.anchored_new_build(path, deps.layout, deps.places, batch, turn, batches)
        working = cw.working_copy_of(deps.layout, deps.places, deps.copies, batch, turn)
    except (cw.NewPlacesRefused, TypeError, ValueError, OSError) as exc:
        raise CheckFailed(str(exc)) from exc
    batch_id, name = str(batch.get("batch_id")), os.path.basename(real)
    if batch_id == deps.running_batch:
        raise CheckFailed(f"{batch_id} is the batch the driver is running now.")
    if batch.get("status") == BATCH_STATUS_RUNNING:
        raise CheckFailed(f"The record of {batch_id} says the batch is running.")
    if turn.get("status") != "done":
        raise CheckFailed(f"Turn {turn.get('id')} of {batch_id} is {turn.get('status')!r}, not done.")
    return _finish_folder(real, batch_id, turn, name, working, cw.LAYOUT_NEW_PLACES)


def _finish_folder(real: str, batch_id: str, turn: dict, name: str, copy_path: str, layout_version: int) -> Folder:
    """The Folder once its place is known: exactly one project file and the timepoints of its deposit."""
    entry = _deposit_entry(turn, name)
    psx = [os.path.basename(p) for p in glob.glob(os.path.join(glob.escape(real), "*.psx"))]
    if len(psx) != 1:
        raise CheckFailed(f"{real} holds {len(psx)} project files; exactly one is expected.")
    if not entry.get("readable_ids"):
        raise CheckFailed(f"The record of {batch_id} names no timepoints for {name}.")
    return Folder(real, batch_id, turn, name, str(copy_path), list(entry["readable_ids"]), psx[0],
                  layout_version=layout_version)


def resolve_folder(path: str, deps: Deps) -> Folder:
    """The Folder for a transect folder path, after the place check; raises CheckFailed with the reason.

    A path under the Voyager 1 stage folder of the new places is a build on them
    (_resolve_new_build); every other path is placed as before, under the Workbench.
    """
    stage = _new_places_stage(deps)
    plain = os.path.normpath(path) if isinstance(path, str) and path else ""
    hold = _held(deps)
    if hold:  # a batch record that cannot be read may claim any folder, old or new
        raise CheckFailed(hold)
    if stage and inside(plain, stage):
        return _resolve_new_build(path, deps)
    if deps.places is None and deps.places_error and not inside(plain, deps.workbench_root):
        raise CheckFailed(cw.places_error_sentence(deps.places_error))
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
    if batch.get("status") == BATCH_STATUS_RUNNING:
        raise CheckFailed(f"The record of {batch_id} says the batch is running.")
    if batch.get("lane") != LANE_VOYAGER1:
        raise CheckFailed(f"{batch_id} is not a Voyager 1 batch (its lane is {batch.get('lane')!r}).")
    turn_id = int(TURN_NAME.match(turn_name).group(1))
    turn = next((t for t in batch["turns"] if isinstance(t, dict) and t.get("id") == turn_id), None)
    shelf = turn.get("shelf") if turn else None
    if not isinstance(shelf, dict) or name not in shelf:
        raise CheckFailed(f"The record of {batch_id} has no Shelf copy for {turn_name}/{name}.")
    if turn.get("status") != "done":
        raise CheckFailed(f"{turn_name} of {batch_id} is {turn.get('status')!r}, not done.")
    return _finish_folder(real, batch_id, turn, name, str(shelf[name]), cw.LAYOUT_OLD_PLACES)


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
    users, unreadable = deps.processes_inside(f.path)
    if users:
        raise CheckFailed(f"Processes are using the folder: {', '.join(users[:5])}.")
    return ("No run holds its lock and no process has it open; "
            f"{unreadable} processes could not be read.")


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


def _created_epoch(upload: dict) -> float:
    """Epoch seconds of an upload record's created_at; raises CheckFailed when it is missing or unreadable."""
    try:
        moment = datetime.fromisoformat(str(upload.get("created_at")))
    except ValueError as exc:
        raise CheckFailed(f"The upload record {upload.get('upload_id')} has no readable creation time.") from exc
    return (moment if moment.tzinfo else moment.replace(tzinfo=AST)).timestamp()


def verified_upload(f: Folder, job: dict, deps: Deps) -> dict:
    """The newest upload attempt (by its record's creation time, whatever its state) for this job and psx, if it passed.

    A queued, running or interrupted attempt newer than a finished one
    fails the check. The newest attempt must be uploaded, carry a strict
    passing checksum check and name this folder's Shelf path.
    """
    attempts = [(_created_epoch(u), n, i) for u in deps.uploads if isinstance(u, dict)
                for n, i in enumerate(u.get("items") or [])
                if isinstance(i, dict) and i.get("job_id") == job.get("job_id") and i.get("psx") == f.psx]
    if not attempts:
        raise CheckFailed(f"No upload of {f.psx} from job {job.get('job_id')} is on record.")
    item = max(attempts, key=lambda a: (a[0], a[1]))[2]
    if item.get("state") != "uploaded":
        raise CheckFailed(f"The upload of {f.psx} is {item.get('state')!r}, not finished.")
    verify = item.get("verify") if isinstance(item.get("verify"), dict) else {}
    if not (verify.get("passed") is True and verify.get("mode") == "strict"):
        raise CheckFailed(f"The upload of {f.psx} did not pass its checksum check.")
    if item.get("shelf_path") != f.shelf_path:
        raise CheckFailed(f"The upload of {f.psx} went to {item.get('shelf_path')}, not {f.shelf_path}.")
    return item


def check_shelf_unchanged(f: Folder, identity: dict, deps: Deps) -> None:
    """Raise CheckFailed unless the Shelf project is exactly the one the upload recorded.

    Compares the project file's size and time, the bundle's file count and
    bytes, and the content digest (the sha256 over every bundle file's
    'path|size|mtime_ns' line, as the manual edit job store computes it).
    """
    shelf = deps.nas_project(f.shelf_path, f.psx)
    if shelf is None or shelf.get("psx_size") is None:
        raise CheckFailed(f"The {f.copy_label} copy of {f.psx} is not the file the upload wrote.")
    count, total = shelf["files_count"], shelf["files_bytes"]
    if (count, total) != (identity.get("files_count"), identity.get("files_bytes")):
        raise CheckFailed(f"The {f.copy_label} project of {f.psx} changed after its upload ({count} files, {total} bytes).")
    if (shelf["psx_size"], shelf["psx_mtime_ns"]) != (identity.get("psx_size"), identity.get("psx_mtime_ns")):
        raise CheckFailed(f"The {f.copy_label} copy of {f.psx} is not the file the upload wrote.")
    if not identity.get("files_digest"):
        raise CheckFailed(f"The upload record of {f.psx} holds no content digest to compare the {f.copy_label} "
                          f"project with.")
    if shelf["files_digest"] != identity["files_digest"]:
        raise CheckFailed(f"The {f.copy_label} project of {f.psx} has the same size but different file times than "
                          f"the upload wrote.")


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
            raise CheckFailed(f"The registry row {rid} is not marked done on the {f.copy_label} copy.")
    check_shelf_unchanged(f, project.get("uploaded_identity") or {}, deps)
    return (f"Job {job.get('job_id')} uploaded it {str(project['uploaded_at'])[:16].replace('T', ' ')} AST; "
            f"the checksum check passed {item['verify'].get('checked_at')}; the {f.copy_label} copy is unchanged.")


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


def _dig(value, *keys):
    """value[k1][k2]... where every step is a dict; None as soon as one is not."""
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def check_footage(f: Folder, deps: Deps) -> str:
    """Pass when every source video exists on the NAS, not empty, at the size recorded when it was pulled.

    A video with no recorded size still needs more than zero bytes, and the
    turn's pull record must not say its sources were changed or missing.
    """
    intact = _dig(f.turn, "verify", "pull", "sources_intact")
    if isinstance(intact, dict) and intact.get("ok") is False:
        raise CheckFailed("The pull record of this turn says its source videos were not intact when pulled.")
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


def _check_other_files(f: Folder, deps: Deps, covered_until: float) -> int:
    """Count the folder's files outside frames/ and the project bundle; raises CheckFailed naming any that fail.

    A file passes when the Shelf holds it with the same size and time, or
    when its time is no newer than the deposit checksum (which covered it; a
    later manual edit upload may have replaced the Shelf copy).
    """
    others = local_other_files(f)
    shelf = deps.nas_listing(f.shelf_path)
    bad = sorted(rel for rel, entry in others.items() if shelf.get(rel) != entry and entry[1] > covered_until)
    if bad:
        raise CheckFailed(f"{len(bad)} files are not on {f.copy_words} with the same size and time and are newer "
                          f"than the deposit checksum match: {', '.join(bad[:3])}.")
    return len(others)


def check_frames(f: Folder, deps: Deps, progress=None, cancel=None) -> tuple[bool | None, str]:
    """(passed, sentence): every frame is on the Shelf by name, size and time, covered by the deposit checksum and unchanged since.

    With deps.fresh_checksum set, every frame is also reread on both sides,
    reporting progress(fraction, sentence); when cancel() turns true that
    step stops and passed is None. Files outside frames/ and the project
    bundle are held to the same standard (see _check_other_files). Raises
    CheckFailed for a failure.
    """
    deposit = _dig(f.turn, "verify", "deposit", "per_folder", f.name) or {}
    if not (deposit.get("passed") is True and deposit.get("mode") == "strict"):
        raise CheckFailed("The deposit of this folder has no passing checksum match on record.")
    covered_until = parse_ast(deposit.get("checked_at")) + DEPOSIT_STAMP_SLACK_S
    local = local_listing(os.path.join(f.path, FRAMES_FOLDER))
    if not local:
        raise CheckFailed("The folder holds no frames.")
    shelf = deps.nas_listing(f"{f.shelf_path}/{FRAMES_FOLDER}")
    for rel, entry in local.items():
        if shelf.get(rel) != entry:
            raise CheckFailed(f"The frame {rel} is missing on {f.copy_words} or differs in size or time.")
    if max(t for _s, t in local.values()) > covered_until:
        raise CheckFailed("A frame changed after the deposit checksum match.")
    others = _check_other_files(f, deps, covered_until)
    line = (f"{len(local):,} frames, {sum(s for s, _t in local.values()) / BYTES_PER_GB:,.1f} GB, match "
            f"{f.copy_words} by name, size and time; the checksum match of {deposit['checked_at']} covered them; "
            f"{others} other files in the folder match {f.copy_words} or are older than that match.")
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
    try:
        folder.fingerprint = folder_fingerprint(folder.path)
    except OSError as exc:
        folder.results.append(("place", False, str(exc)))
        return folder
    folder.bytes = cw.folder_bytes(folder.path)
    folder.results.append(("place", True, f"Turn {folder.turn.get('id')} of {folder.batch_id}, done; "
                                          f"{folder.copy_label} copy {folder.shelf_path}."))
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
            and _changed_since(folder):
        folder.results[-1] = ("frames", False, "The folder changed while it was being checked; check it again.")
    return folder


def _changed_since(folder: Folder) -> bool:
    """True when the folder's fingerprint differs now, or the folder can no longer be read."""
    try:
        return folder_fingerprint(folder.path) != folder.fingerprint
    except OSError:
        return True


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

OLD_PLACE_WORDS = "the Workbench on the old places ({root})"
NEW_PLACE_WORDS = "the Voyager 1 stage on the new places ({stage})"


def list_batches(deps: Deps) -> list[dict]:
    """Every batch that still holds a transect folder, on the old places and the new, newest first, the running one flagged.

    Returns:
        [{"batch_id", "running", "status", "run_id", "place" (where its folders are, in plain words),
          "turns": [{"turn", "turn_id", "turn_status",
          "folders": [{"path", "folder", "transect", "readable_ids", "shelf_path", "bytes"}]}]}];
        a batch whose record cannot be read is still listed, with an empty status and no Shelf paths.
        A batch on the new places (from deps.list_batch_records, placed by the path library)
        also carries "layout_version": 2, and each of its folders "working_copy", the
        copy the copies index gives ("" when it gives none); its shelf_path is the same.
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
                        "place": OLD_PLACE_WORDS.format(root=root), "turns": turns})
    out += _new_places_batches(deps)
    return sorted(out, key=lambda batch: batch["batch_id"], reverse=True)


def _new_places_batches(deps: Deps) -> list[dict]:
    """The batches on the new places that still hold a Voyager 1 folder on this machine; [] without settings or records."""
    try:
        stage = _new_places_stage(deps) if deps.list_batch_records else None
    except CheckFailed:
        return []
    if stage is None:
        return []
    out = []
    records, _unreadable = cw.split_batch_records(deps.list_batch_records())
    for record in records:
        try:
            if not isinstance(record, dict) or cw.layout_of(record) != cw.LAYOUT_NEW_PLACES:
                continue
        except cw.NewPlacesRefused:
            continue
        listed = (_new_places_turn(record, turn, deps) for turn in cw._turns_on_new_places(record))
        turns = [turn for turn in listed if turn]
        if turns:
            batch_id = str(record.get("batch_id") or "")
            out.append({"batch_id": batch_id, "running": batch_id == deps.running_batch,
                        "status": str(record.get("status") or ""), "run_id": str(record.get("run_id") or ""),
                        "place": NEW_PLACE_WORDS.format(stage=stage), "layout_version": cw.LAYOUT_NEW_PLACES,
                        "turns": turns})
    return out


def _new_places_turn(record: dict, turn: dict, deps: Deps) -> dict | None:
    """One turn of a batch on the new places with its folder, or None when the path library gives none on disk."""
    try:
        path = cw.build_folder(deps.layout, deps.places, record, turn)
    except (cw.NewPlacesRefused, TypeError, ValueError):   # a record that cannot be read lists nothing
        return None
    if os.path.islink(path) or not os.path.isdir(path):
        return None
    try:
        working = cw.working_copy_of(deps.layout, deps.places, deps.copies, record, turn)
    except (cw.NewPlacesRefused, TypeError, ValueError):
        working = ""
    name = os.path.basename(path)
    folder = {"path": path, "folder": name, "transect": name.removesuffix(cw.PROJECT_SUFFIX),
              "readable_ids": list(_deposit_entry(turn, name).get("readable_ids") or []),
              "shelf_path": working, "working_copy": working, "bytes": cw.folder_bytes(path)}
    return {"turn": str(turn.get("transect_folder") or ""), "turn_id": turn.get("id"),
            "turn_status": str(turn.get("status") or ""), "folders": [folder]}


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

def _sentences(lines) -> str:
    """The sentences of a verdict or a recheck joined into one log note."""
    return " | ".join(str(line) for line in lines)


def log_row(f: Folder, initials: str, freed: int, verdict: dict, status: str = cw.LOG_STATUS, error: str = "") -> dict:
    """The processing_log row for one removal, over clean_workbench.PROCESSING_LOG_COLUMNS.

    The notes carry the whole evidence: every sentence of the stored verdict
    (including the frames checksum sentence) with the time it was checked,
    then every sentence of the recheck made at the click. A partial removal
    (status LOG_STATUS_PARTIAL) names its error and the bytes counted before it.
    """
    stored = _sentences(c.get("sentence") for c in verdict.get("checks") or [] if isinstance(c, dict))
    again = _sentences(line for _k, _ok, line in f.results)
    head = (f"removal failed part way ({error}); counted {freed} bytes before it" if status == LOG_STATUS_PARTIAL
            else f"removed {freed} bytes after every check passed")
    return {
        "timestamp": datetime.now(AST).isoformat(timespec="seconds"), "module": cw.LOG_MODULE,
        "origin": cw.LOG_ORIGIN, "purpose": f"clear finished Workbench folder by {initials}: {', '.join(f.readable_ids)}",
        "status": status, "duration_s": "", "source_uri": f.path, "destination_uri": f.shelf_path,
        "notes": f"{head}. Checked {verdict.get('checked_at')}: {stored.rstrip('.')}. Rechecked at the click: {again}",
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
    except ValueError as exc:
        result["error"] = f"Could not remove {again.path}: {exc}"
        return result
    except OSError as exc:
        result["error"] = _partial_removal(again, initials, verdict, deps, str(exc))
        return result
    result.update({"removed": True, "bytes": done["bytes"]})
    try:
        deps.append_log(log_row(again, initials, done["bytes"], verdict))
    except OSError as exc:
        result["error"] = f"The folder was removed but its processing log row could not be written: {exc}"
    return result


def _partial_removal(again: Folder, initials: str, verdict: dict, deps: Deps, why: str) -> str:
    """Log a removal that failed part way (status 'partial') and return the sentence that reports it."""
    sentence = f"Could not remove {again.path}: {why}. Part of the folder may be gone."
    try:
        deps.append_log(log_row(again, initials, again.bytes, verdict, LOG_STATUS_PARTIAL, why))
    except OSError as exc:
        return f"{sentence} Its processing log row could not be written: {exc}"
    return f"{sentence} A partial row was written to the processing log."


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
    """A function that runs one shell command on the NAS and returns (rc, stdout, stderr).

    Raises OSError ("the NAS did not answer ...") when the command times out.
    """
    base = ["ssh", "-i", key, "-o", "BatchMode=yes", "-o", f"ConnectTimeout={SSH_CONNECT_TIMEOUT_S}", f"{user}@{host}"]

    def run(command: str, timeout: int = REMOTE_TIMEOUT_S) -> tuple:
        try:
            p = subprocess.run(base + [command], capture_output=True, text=True, errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise OSError(f"the NAS did not answer within {timeout} seconds") from exc
        return p.returncode, p.stdout, p.stderr
    return run


def _answered(rc: int, err: str, what: str) -> None:
    """Raise OSError("the NAS did not answer ...") when ssh itself failed (exit 255)."""
    if rc == SSH_FAILED_RETURN_CODE:
        raise OSError(f"the NAS did not answer while {what}: {err.strip()[:200]}")


def parse_epoch_ns(stamp: str) -> int:
    """Nanoseconds since the epoch from find's %T@ text ('1791497165.3980415590'), read as an exact decimal.

    Never goes through float, which holds only about 16 digits. Raises ValueError for text that is not a time.
    """
    seconds, _dot, fraction = stamp.strip().partition(".")
    if not seconds.isdigit() or (fraction and not fraction.isdigit()):
        raise ValueError(f"{stamp!r} is not a file time")
    return int(seconds) * NS_PER_S + int((fraction + "0" * NS_DIGITS)[:NS_DIGITS])


def nas_listing_fn(run: Callable) -> Callable[[str], dict]:
    """A reader of {relative path: (bytes, mtime second)} for one NAS folder, files only, any depth."""
    def listing(path: str) -> dict:
        rc, out, err = run(f"find {shlex.quote(path)} -type f -printf '%P\\t%s\\t%T@\\n'")
        _answered(rc, err, f"listing {path}")
        if rc != 0:
            raise OSError(f"listing {path} on the NAS failed: {err.strip()[:200]}")
        result = {}
        for line in out.splitlines():
            rel, size, stamp = line.rsplit("\t", 2)
            result[rel] = (int(size), parse_epoch_ns(stamp) // NS_PER_S)
        return result
    return listing


def nas_sizes_fn(run: Callable) -> Callable[[list], dict]:
    """A reader of {path: bytes} for NAS files, following links; a missing file is absent from the result.

    Raises OSError ("the NAS did not answer ...") when ssh fails, so an unreachable NAS is never read as missing files.
    """
    def sizes(paths: list) -> dict:
        result = {}
        for start in range(0, len(paths), SIZE_STAT_CHUNK):
            chunk = paths[start:start + SIZE_STAT_CHUNK]
            rc, out, err = run("stat -L --printf='%s\\t%n\\n' " + " ".join(shlex.quote(p) for p in chunk))
            _answered(rc, err, "reading source video sizes")
            if rc not in STAT_OK_RETURN_CODES:
                raise OSError(f"reading source video sizes on the NAS failed (exit {rc}): {err.strip()[:200]}")
            for line in out.splitlines():
                size, name = line.split("\t", 1)
                result[name] = int(size)
        return result
    return sizes


def _walk_order(entries: dict) -> list[str]:
    """The relative paths of `entries` in os.walk order: each folder's files sorted, then its sorted subfolders."""
    files_in: dict[str, list[str]] = {}
    subs_in: dict[str, set[str]] = {}
    for rel in entries:
        folder, _slash, name = rel.rpartition("/")
        files_in.setdefault(folder, []).append(name)
        while folder:
            parent = folder.rpartition("/")[0]
            subs_in.setdefault(parent, set()).add(folder)
            folder = parent
    order: list[str] = []

    def visit(folder: str) -> None:
        for name in sorted(files_in.get(folder, [])):
            order.append(f"{folder}/{name}" if folder else name)
        for sub in sorted(subs_in.get(folder, []), key=lambda p: p.rpartition("/")[2]):
            visit(sub)
    visit("")
    return order


def project_digest(entries: dict) -> dict:
    """{"files_count", "files_bytes", "files_digest"} for a project bundle, as manualedit/jobstore.py project_identity computes it.

    Parameters:
        entries: {relative path: (bytes, mtime_ns)} for every file under the <stem>.files folder.

    The bundle's own top-level 'lock' file is left out. The digest is the
    sha256 of the 'relpath|size|mtime_ns' lines joined by newlines, in os.walk
    order with folders and files sorted.
    """
    kept = {rel: v for rel, v in entries.items() if rel != METASHAPE_LOCK}
    lines = [f"{rel}|{kept[rel][0]}|{kept[rel][1]}" for rel in _walk_order(kept)]
    return {"files_count": len(kept), "files_bytes": sum(size for size, _ns in kept.values()),
            "files_digest": hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()}


def _parse_ns_listing(out: str) -> dict:
    """{relative path: (bytes, mtime_ns)} from find '%P\\t%s\\t%T@' lines."""
    result = {}
    for line in out.splitlines():
        rel, size, stamp = line.rsplit("\t", 2)
        result[rel] = (int(size), parse_epoch_ns(stamp))
    return result


def nas_project_fn(run: Callable) -> Callable[[str, str], dict]:
    """A reader of one Shelf project's identity: {"psx_size", "psx_mtime_ns"} plus project_digest of its .files folder.

    Times are read to the nanosecond from find's decimal text. "psx_size" is
    None when the project file is not in the Shelf folder. Raises OSError
    when the NAS does not answer or the bundle cannot be listed.
    """
    def project(shelf_path: str, psx: str) -> dict:
        bundle = f"{shelf_path}/{psx[:-len(PSX_SUFFIX)]}{FILES_SUFFIX}"
        rc, out, err = run(f"find {shlex.quote(bundle)} ! -type d ! -xtype d -printf '%P\\t%s\\t%T@\\n'")
        _answered(rc, err, f"listing {bundle}")
        if rc != 0:
            raise OSError(f"listing {bundle} on the NAS failed: {err.strip()[:200]}")
        identity = project_digest(_parse_ns_listing(out))
        rc, out, err = run(f"find {shlex.quote(shelf_path)} -maxdepth 1 -type f -printf '%P\\t%s\\t%T@\\n'")
        _answered(rc, err, f"listing {shelf_path}")
        if rc != 0:
            raise OSError(f"listing {shelf_path} on the NAS failed: {err.strip()[:200]}")
        size, mtime_ns = _parse_ns_listing(out).get(psx, (None, None))
        return {**identity, "psx_size": size, "psx_mtime_ns": mtime_ns}
    return project


def _itemize_problems(stdout: str) -> list[str]:
    """The rsync --itemize-changes lines that mean a difference: any line that does not start with '.'.

    A '.' lead means nothing would be transferred (a folder, or attributes only).
    """
    return [ln.strip() for ln in stdout.splitlines() if ln.strip() and not ln.startswith(".")]


def _checksum_command(cfg_ssh: str, list_file: str, local_dir: str, target: str) -> list[str]:
    """The rsync argv for one chunk: archive, checksum, dry run only, itemized, at idle disk and cpu priority."""
    return ["ionice", "-c3", "nice", "-n", "19", "rsync", "-a", "--checksum", "--dry-run", "--itemize-changes",
            f"--timeout={RSYNC_IO_TIMEOUT_S}", "--from0", f"--files-from={list_file}", "-e", cfg_ssh, local_dir, target]


def _kill_group(proc: subprocess.Popen) -> None:
    """Kill rsync and the ssh it started (its own process group), then reap it."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        proc.kill()
    proc.communicate()


def _run_chunk(command: list[str], cancel) -> tuple[bool, list[str]]:
    """Run one rsync chunk, polling `cancel`; (clean, problem lines).

    Clean only when rsync exits 0 and itemizes no difference. A stop, a
    timeout, a non-zero exit (including a partial transfer) or a command that
    cannot start is never clean and says why.
    """
    try:
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
                                start_new_session=True)
    except OSError as exc:
        return False, [f"the comparison could not start: {exc}"]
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
    rsh = (f"ssh -i {shlex.quote(key)} -o BatchMode=yes -o ConnectTimeout={SSH_CONNECT_TIMEOUT_S} "
           f"-o ServerAliveInterval={SSH_ALIVE_INTERVAL_S} -o ServerAliveCountMax={SSH_ALIVE_MAX_MISSES}")

    def compare(local_dir: str, remote_dir: str, progress=None, cancel=None) -> tuple:
        files = sorted(os.path.relpath(os.path.join(r, n), local_dir)
                       for r, _d, names in os.walk(local_dir, onerror=raise_walk_error) for n in names)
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


def processes_inside(path: str) -> tuple[list[str], int]:
    """(hits, unreadable): 'pid name' for every process whose working folder, command line or open file lies inside `path`,
    and how many processes could not be read (another user's process, for one).

    A process that exits while it is being read is not counted as unreadable.
    """
    hits, unreadable = [], 0
    for proc in glob.glob("/proc/[0-9]*"):
        try:
            links = [os.readlink(f"{proc}/cwd")] + [os.readlink(fd) for fd in glob.glob(f"{proc}/fd/*")]
            args = Path(f"{proc}/cmdline").read_bytes().split(b"\0")
            name = Path(f"{proc}/comm").read_text().strip()
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            unreadable += 1
            continue
        words = links + [a.decode("utf-8", "replace") for a in args if a]
        if any(w.startswith("/") and inside(w, path) for w in words):
            hits.append(f"{os.path.basename(proc)} {name}")
    return hits, unreadable


def _nas_config() -> tuple[dict, dict, str]:
    """(nas.yaml settings, its defaults, the Workbench root); raises ValueError naming the file when unreadable."""
    import yaml  # third party; imported here so the tests run without it
    try:
        cfg = yaml.safe_load(NAS_YAML.read_text(encoding="utf-8"))
        defaults = cfg["defaults"]
        return cfg, defaults, defaults["workbench_root"]
    except (OSError, yaml.YAMLError, KeyError, TypeError) as exc:
        raise ValueError(f"Could not read the driver's NAS settings {NAS_YAML}: {exc}") from exc


def edit_bench_roots(jobs: list) -> dict:
    """{label: path} of every Edit bench the manual edit panel protects: the admin setting and each job's own.

    Raises ValueError (naming the settings file) when the admin settings cannot be read.
    """
    found = {}
    default = load_json(MANUAL_EDIT_SETTINGS).get("edit_bench_default")
    if isinstance(default, str) and os.path.isabs(default):
        found["the Edit bench (admin setting)"] = default
    for job in jobs:
        bench = job.get("edit_bench") if isinstance(job, dict) else None
        if isinstance(bench, str) and os.path.isabs(bench):
            found.setdefault(f"the Edit bench of job {job.get('job_id')}", bench)
    return found


def _excluded_roots(cfg: dict, defaults: dict, root: str, jobs: list) -> dict:
    """Every folder the clearing never touches: the benches, the Voyager 2 and VIGIL stages and the transfer ledger."""
    try:
        excluded = {"the Edit bench": os.path.join(root, "editbench"),
                    "the Voyager 2 stage": defaults["voyager2_stage_root"],
                    "the VIGIL stage": defaults["vigil_stage_root"], "the in-flight transfer ledger": cfg["inflight_dir"]}
    except KeyError as exc:
        raise ValueError(f"The driver's NAS settings {NAS_YAML} lack {exc}") from exc
    known = set(excluded.values())
    for label, path in edit_bench_roots(jobs).items():
        if path not in known:
            excluded[label] = path
            known.add(path)
    return excluded


def _import_registry():
    """The TCRMP 3D registry library; its folder joins sys.path once. Raises ValueError when it cannot be imported."""
    if str(REGISTRY_LIB_DIR) not in sys.path:
        sys.path.insert(0, str(REGISTRY_LIB_DIR))
    try:
        import registry  # read under its own lock
    except ImportError as exc:
        raise ValueError(f"Could not load the TCRMP 3D registry from {REGISTRY_LIB_DIR}: {exc}") from exc
    return registry


def _load_places() -> tuple:
    """(path library, places settings, "") or (library or None, None, why): the 3D places settings, read once."""
    if str(REGISTRY_LIB_DIR) not in sys.path:
        sys.path.insert(0, str(REGISTRY_LIB_DIR))
    try:
        import layout3d  # the path library beside the registry; it alone reads places3d.json
    except (ImportError, SyntaxError) as exc:
        return None, None, f"the path library in {REGISTRY_LIB_DIR} could not be loaded: {exc}"
    try:
        return layout3d, layout3d.load_settings(), ""
    except (OSError, ValueError, TypeError) as exc:
        return layout3d, None, str(exc)


def load_batch_records(runs_dir: Path = RUNS_DIR) -> list[dict]:
    """Every driver batch record under `runs_dir` (<batch id>/batch.json), read by clean_workbench.read_batch_records.

    A record that does not open, parse or have the shape comes back as a stand-in naming
    its file, so every check refuses every folder while it is there (_held).

    Raises:
        OSError: `runs_dir` cannot be listed.
    """
    return cw.read_batch_records(runs_dir, lambda path: load_json(Path(path)))


def _working_copies(registry) -> list:
    """The current working copy lines of the copies index, through the registry library; [] when it has none."""
    reader = getattr(registry, "copies_for", None)
    if reader is None:
        return []
    try:
        return list(reader(what=cw.COPY_WHAT_WORKING))
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(f"Could not read the copies index through the registry library: {exc}") from exc


def _running_batch() -> str:
    """The batch id in the driver's runs/current file, or '' when there is none."""
    current = RUNS_DIR / "current"
    try:
        return current.read_text(encoding="utf-8").strip() if current.exists() else ""
    except OSError as exc:
        raise ValueError(f"Could not read the running batch {current}: {exc}") from exc


def real_deps(fresh: bool = True) -> Deps:
    """Deps wired to this machine: nas.yaml, the driver's batch records, the registry and the NAS over ssh.

    Built anew for each folder, so the registry, job and upload records are current.

    Parameters:
        fresh: True wires the full frame checksum (check_folder runs it after the name, size and
            time comparison); False leaves it out, as the command line does without --fresh-checksum.

    The 3D places settings, every batch record and the working copy lines of the copies
    index are read too, so a build on the new places is checked against its working copy;
    settings that do not read leave every such build refused with the reason.

    Raises:
        ValueError: with a sentence naming the file or library, when nas.yaml, the manual edit
            settings, the running batch record, the registry or the copies index cannot be read.
    """
    cfg, defaults, root = _nas_config()
    registry = _import_registry()
    layout, places, places_error = _load_places()
    run = ssh_runner(cfg["host"], cfg["user"], cfg["key"])
    jobs = load_records(JOBS_DIR, "ME")
    try:
        rows = registry.load()
        source_roots = list(cfg["source_roots"]) + [cfg["merged_root"]]
    except (OSError, RuntimeError, KeyError, ValueError) as exc:
        raise ValueError(f"Could not read the TCRMP 3D registry or the driver's NAS roots: {exc}") from exc
    return Deps(
        workbench_root=root, excluded_roots=_excluded_roots(cfg, defaults, root, jobs), nas_host=cfg["host"],
        source_roots=source_roots, running_batch=_running_batch(),
        rows=rows, jobs=jobs, uploads=load_records(UPLOADS_DIR, "UP"),
        load_batch=lambda batch_id: load_json(RUNS_DIR / batch_id / "batch.json"),
        nas_listing=nas_listing_fn(run), nas_sizes=nas_sizes_fn(run), nas_project=nas_project_fn(run),
        is_live=registry.run_is_live, processes_inside=processes_inside,
        fresh_checksum=fresh_checksum_fn(cfg["host"], cfg["user"], cfg["key"]) if fresh else None,
        rmtree=shutil.rmtree,
        append_log=lambda row: cw.append_processing_log(row, str(PROCESSING_LOG)),
        layout=layout, places=places, places_error=places_error, list_batch_records=load_batch_records,
        copies=_working_copies(registry) if places is not None else [],
    )


__all__ = [
    "CHECK_ORDER", "CHECK_LABELS", "VERDICT_MAX_AGE_S", "Deps", "real_deps", "list_batches", "check_folder",
    "clear_folder", "folder_fingerprint",
]
