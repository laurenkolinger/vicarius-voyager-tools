#!/usr/bin/env python3
"""
Module: voyagertools/clean_workbench.py
Purpose: The clean workbench tool (program spec section 7, tool 2): find
         every processing folder left under the Workbench roots, match each
         to the registry rows whose processing location is on the Shelf,
         compare the local copy to the Shelf copy by file name and size, and
         delete a local copy only when the two are identical, anchored inside
         a Workbench root, with one processing_log row per deletion. The
         walk, the anchor and the delete skip every excluded root (program
         D Amendment 1, A1.1): the Edit bench, the Voyager 2 and VIGIL
         stages and the in-flight transfer ledger, which sit inside the
         Workbench by default and hold folders with Voyager 1 names.
Inputs:  the Workbench roots from the Carousel's nas.yaml, the excluded
         roots the caller reads from the same configuration, registry rows,
         a local snapshot function (driver.verify.local_snapshot shape) and a
         remote snapshot function (driver.remote.snapshot shape), a liveness
         probe (registry.run_is_live), an rmtree function.
Outputs: plans as plain dicts, deletions on disk, processing_log rows.

Snapshot shape (both sides): {relative path: {"kind": "f", "size": bytes} |
{"kind": "l", "target": text} | {"kind": "s"}}. The processing lock file is
left out of the comparison on both sides, as the Carousel does, because it
is a control file and never folder content.
"""
from __future__ import annotations

import csv
import fcntl
import io
import os
import posixpath
import re
import shutil
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta, timezone

# A processing folder is named {SITE}_{T#}_3D (MRS_T1_3D). Until 2026-09-08 it
# carried a season and ended "_3dprocessing", specific enough that a suffix test
# was a safe guard on its own; "_3D" is not, so this tests the whole shape.
# Mirrors naming3d.PROCESSING_FOLDER_NAME; the suite below pins the two equal.
PROCESSING_FOLDER_NAME = re.compile(r"^[A-Za-z0-9]+_T[0-9]+_3D\Z")
LOCK_NAME = ".processing.lock"
# How deep under a Workbench root the walk looks for processing folders:
# <root>/<batch>/turnNNN/<season>/<folder> is four levels down, and a batch in
# the Voyager 1 stage (<root>/voyager1_stage/<batch>/..., nas.yaml
# defaults.voyager1_stage_root, 2026-11-03) adds one level.
MAX_WALK_DEPTH = 5
# A walk that meets more entries than this stops and reports it, so a
# Workbench with a runaway tree never hangs the page.
MAX_WALK_ENTRIES = 50000
LOCATION_PATTERN = re.compile(r"^(?P<host>[A-Za-z0-9.\-]+):(?P<path>/.*)$")
AST = timezone(timedelta(hours=-4))

STATUS_IDENTICAL = "identical"
STATUS_DIFFERS = "differs"
STATUS_NO_ROW = "no registry row"
STATUS_NOT_SHELVED = "not on the Shelf"
STATUS_LIVE = "processing right now"
STATUS_ERROR = "error"

PROCESSING_LOG_COLUMNS = ["timestamp", "module", "origin", "purpose", "status", "duration_s",
                          "source_uri", "destination_uri", "notes"]
LOG_MODULE = "voyager_tools"
LOG_ORIGIN = "USER"
LOG_STATUS = "deleted"
# The label an excluded root carries when the caller passes bare paths.
EXCLUDED_LABEL = "an excluded folder"


def split_location(location) -> tuple[str | None, str]:
    """(host, path) for a "host:/path" location, (None, path) for a plain path, (None, "") for blank."""
    text = str(location or "").strip()
    match = LOCATION_PATTERN.match(text)
    if match:
        return match["host"], match["path"]
    return None, text


def _require_roots(roots) -> list[str]:
    """`roots` as a list of absolute path strings."""
    if isinstance(roots, (str, bytes)) or not isinstance(roots, Iterable):
        raise TypeError(f"workbench roots must be a list of absolute paths, got {type(roots).__name__}")
    out = []
    for root in roots:
        if not isinstance(root, str) or not os.path.isabs(root):
            raise ValueError(f"a Workbench root must be an absolute path, got {root!r}")
        out.append(root.rstrip("/") or "/")
    return out


def normalise_excludes(exclude_roots) -> list[tuple[str, str]]:
    """The excluded roots as [(label, absolute path)], validated.

    Parameters:
        exclude_roots: a mapping {label: absolute path}, or an iterable of
            absolute paths (each labelled EXCLUDED_LABEL) or of (label,
            path) pairs, the shape this function returns.

    Raises:
        TypeError: for a single string, a non-iterable or a non-string path.
        ValueError: for a blank or relative path.
    """
    if isinstance(exclude_roots, (str, bytes)) or not isinstance(exclude_roots, (Mapping, Iterable)):
        raise TypeError(f"excluded roots must be a mapping or a list of absolute paths, "
                        f"got {type(exclude_roots).__name__}")
    if isinstance(exclude_roots, Mapping):
        pairs = list(exclude_roots.items())
    else:
        pairs = [item if isinstance(item, tuple) and len(item) == 2 else (EXCLUDED_LABEL, item) for item in exclude_roots]
    out = []
    for label, path in pairs:
        if not isinstance(path, str):
            raise TypeError(f"an excluded root must be a path string, got {type(path).__name__}")
        if not path.strip() or not os.path.isabs(path):
            raise ValueError(f"an excluded root must be an absolute path, got {path!r}")
        out.append((str(label), os.path.normpath(path)))
    return out


def _inside(path: str, root: str) -> bool:
    """True when `path` is `root` or lies under it (both already normalised)."""
    return path == root or path.startswith(root.rstrip("/") + "/")


def excluded_by(path: str, excludes: list[tuple[str, str]]) -> tuple[str, str] | None:
    """The (label, root) of the first excluded root `path` lies in, by its written or its real path; None otherwise."""
    written, real = os.path.normpath(path), os.path.realpath(path)
    for label, root in excludes:
        if _inside(written, root) or _inside(real, os.path.realpath(root)):
            return label, root
    return None


def find_processing_folders(roots, listdir: Callable = os.listdir, isdir: Callable = os.path.isdir,
                            islink: Callable = os.path.islink, *, exclude_roots=()) -> dict:
    """Every processing folder under the Workbench roots, at most MAX_WALK_DEPTH levels down.

    A processing folder is a directory whose name matches PROCESSING_FOLDER_NAME;
    the walk never enters one, skips hidden names, symlinked directories and
    every excluded root, and stops after MAX_WALK_ENTRIES entries.

    Parameters:
        roots: absolute Workbench roots (a missing root is reported, not raised).
        listdir, isdir, islink: injectable for tests.
        exclude_roots: see normalise_excludes; a root inside one is reported and skipped.

    Returns:
        {"folders": [{"path", "name", "root"}] sorted by path, "problems": [sentences]}.
    """
    roots = _require_roots(roots)
    excludes = normalise_excludes(exclude_roots)
    folders, problems = [], []
    budget = [MAX_WALK_ENTRIES]
    for root in roots:
        if not isdir(root):
            problems.append(f"Workbench root {root} does not exist or is not a directory.")
            continue
        hit = excluded_by(root, excludes)
        if hit:
            problems.append(f"Workbench root {root} lies inside {hit[0]} {hit[1]}; it is not scanned.")
            continue
        _walk(root, root, 0, folders, problems, budget, (listdir, isdir, islink), excludes)
    folders.sort(key=lambda f: f["path"])
    return {"folders": folders, "problems": problems}


def _walk(root, folder, depth, found, problems, budget, fs, excludes) -> None:
    """One level of the bounded walk (see find_processing_folders); fs is (listdir, isdir, islink)."""
    listdir, isdir, islink = fs
    if depth > MAX_WALK_DEPTH or budget[0] <= 0:
        return
    try:
        names = sorted(listdir(folder))
    except OSError as exc:
        problems.append(f"Could not list {folder}: {exc}.")
        return
    for name in names:
        budget[0] -= 1
        if budget[0] <= 0:
            problems.append(f"Stopped after {MAX_WALK_ENTRIES} entries under {root}; the tree is too large to scan.")
            return
        path = os.path.join(folder, name)
        if name.startswith(".") or islink(path) or not isdir(path) or excluded_by(path, excludes):
            continue
        if PROCESSING_FOLDER_NAME.match(name):
            found.append({"path": path, "name": name, "root": root})
            continue
        _walk(root, path, depth + 1, found, problems, budget, fs, excludes)


def rows_for_folder(folder_path: str, rows) -> list[dict]:
    """The registry rows that name this processing folder: by processing_folder, or by the last path segment of processing_location."""
    name = os.path.basename(folder_path.rstrip("/"))
    matched = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        recorded = os.path.basename(str(row.get("processing_folder") or "").rstrip("/"))
        _host, location = split_location(row.get("processing_location"))
        if name and (recorded == name or os.path.basename(location.rstrip("/")) == name):
            matched.append(dict(row))
    return matched


def shelf_path_for(rows) -> str | None:
    """The Shelf path the matched rows record, or None when none of them is on the Shelf.

    Every matched row must agree; a disagreement is treated as not shelved
    (the caller shows the rows and lets a person look).
    """
    paths = set()
    for row in rows:
        host, path = split_location(row.get("processing_location"))
        if host and path:
            paths.add(path)
    if len(paths) == 1:
        return paths.pop()
    return None


def _size_of(entry: Mapping) -> int:
    """The byte size of a snapshot entry (0 for links and specials)."""
    size = entry.get("size", 0) if entry.get("kind") == "f" else 0
    return int(size) if isinstance(size, (int, float)) and size >= 0 else 0


def compare_snapshots(local, remote) -> dict:
    """Name-and-size comparison of two snapshots with the lock file left out of both.

    Returns:
        {"identical": bool, "mismatches": [sentences], "files": n, "bytes": n}.

    Raises:
        TypeError: when either snapshot is not a mapping.
    """
    if not isinstance(local, Mapping) or not isinstance(remote, Mapping):
        raise TypeError("snapshots must be mappings of relative path to entry")
    local = {k: v for k, v in local.items() if k != LOCK_NAME}
    remote = {k: v for k, v in remote.items() if k != LOCK_NAME}
    mismatches = []
    for rel in sorted(local):
        mine, theirs = local[rel], remote.get(rel)
        if theirs is None:
            mismatches.append(f"missing on the Shelf: {rel}")
        elif mine.get("kind") != theirs.get("kind"):
            mismatches.append(f"kind differs for {rel}: local {mine.get('kind')}, Shelf {theirs.get('kind')}")
        elif mine.get("kind") == "f" and _size_of(mine) != _size_of(theirs):
            mismatches.append(f"size differs for {rel}: local {_size_of(mine)}, Shelf {_size_of(theirs)}")
        elif mine.get("kind") == "l" and mine.get("target") != theirs.get("target"):
            mismatches.append(f"link target differs for {rel}")
    for rel in sorted(set(remote) - set(local)):
        mismatches.append(f"only on the Shelf: {rel}")
    files = [v for v in local.values() if v.get("kind") == "f"]
    return {"identical": not mismatches, "mismatches": mismatches, "files": len(files),
            "bytes": sum(_size_of(v) for v in files)}


def plan_folder(path: str, rows, local_snapshot_fn: Callable, remote_snapshot_fn: Callable,
                is_live_fn: Callable, *, is_new_store: Callable | None = None) -> dict:
    """What the tool knows about one processing folder and whether it may be deleted.

    Parameters:
        path: the local processing folder.
        rows: every registry row (matched here by folder name).
        local_snapshot_fn(path) -> snapshot; remote_snapshot_fn(shelf_path) -> snapshot.
        is_live_fn(row_like) -> bool: registry.run_is_live over {"processing_location": path}.
        is_new_store(location) -> a store path or None (store_path_test): a row whose
            processing location lies in a store of the new places is a build on them, so this
            old folder is never compared with it. None keeps the old places' reading exactly.

    Returns:
        {"path", "name", "readable_ids", "shelf_path", "status", "mismatches",
         "files", "bytes", "deletable", "detail"}; a snapshot failure is
         status "error" with the message in detail, never an exception.
    """
    matched = rows_for_folder(path, rows)
    ids = [str(r.get("readable_id") or "") for r in matched]
    plan = {"path": path, "name": os.path.basename(path.rstrip("/")), "readable_ids": ids, "shelf_path": None,
            "status": "", "mismatches": [], "files": 0, "bytes": 0, "deletable": False, "detail": ""}
    if not matched:
        plan["status"] = STATUS_NO_ROW
        plan["detail"] = "No registry row names this folder; look at it by hand before removing anything."
        return plan
    on_new = rows_on_new_places(matched, is_new_store)
    if on_new:
        plan["status"] = STATUS_NOT_SHELVED
        plan["detail"] = on_new
        return plan
    shelf_path = shelf_path_for(matched)
    plan["shelf_path"] = shelf_path
    if shelf_path is None:
        plan["status"] = STATUS_NOT_SHELVED
        plan["detail"] = "The registry does not place this transect on the Shelf, so there is no copy to compare against."
        return plan
    if is_live_fn({"processing_location": path}):
        plan["status"] = STATUS_LIVE
        plan["detail"] = "A process holds this folder's lock; wait for it to finish."
        return plan
    try:
        result = compare_snapshots(local_snapshot_fn(path), remote_snapshot_fn(shelf_path))
    except Exception as exc:  # noqa: BLE001  (an ssh or disk failure is a line in the table, not a crash)
        plan["status"] = STATUS_ERROR
        plan["detail"] = f"Could not compare the two copies: {exc}"
        return plan
    plan.update({"mismatches": result["mismatches"], "files": result["files"], "bytes": result["bytes"]})
    plan["status"] = STATUS_IDENTICAL if result["identical"] else STATUS_DIFFERS
    plan["deletable"] = result["identical"]
    plan["detail"] = ("The Shelf copy matches file for file; the local copy can go."
                      if result["identical"] else f"{len(result['mismatches'])} difference(s); keep the local copy.")
    return plan


def rows_on_new_places(rows, is_new_store: Callable | None, columns=("processing_location",)) -> str:
    """The sentence for matched rows with a location cell in a store of the new places, or "" (also when no test is given)."""
    if is_new_store is None:
        return ""
    for row in rows:
        for column in columns:
            location = str(row.get(column) or "").strip()
            found = is_new_store(location) if location else None
            if found:
                ids = ", ".join(str(r.get("readable_id") or "") for r in rows) or "this transect"
                store = store_name(found)
                if store is None:
                    return UNSAFE_ROW.format(ids=ids, location=location)
                return NEW_STORE_ROW.format(ids=ids, store=store, location=location)
    return ""


def plan(roots, rows, local_snapshot_fn: Callable, remote_snapshot_fn: Callable, is_live_fn: Callable,
         find_fn: Callable = find_processing_folders, *, exclude_roots=(), is_new_store: Callable | None = None) -> dict:
    """The whole table: one plan per processing folder under the Workbench roots, excluded roots skipped.

    is_new_store: see plan_folder; None keeps the old places' reading exactly.

    Returns:
        {"roots": [...], "folders": [plan_folder dicts], "problems": [sentences],
         "excluded": [{"label", "path"}] (the roots the walk skipped)}.
    """
    excludes = normalise_excludes(exclude_roots)
    found = find_fn(roots, exclude_roots=excludes)
    plans = [plan_folder(f["path"], rows, local_snapshot_fn, remote_snapshot_fn, is_live_fn,
                         is_new_store=is_new_store) for f in found["folders"]]
    return {"roots": _require_roots(roots), "folders": plans, "problems": found["problems"],
            "excluded": [{"label": label, "path": path} for label, path in excludes]}


def anchored(path, roots, *, exclude_roots=()) -> str:
    """The real path of a processing folder that sits inside one of the Workbench roots and in no excluded root.

    Raises:
        TypeError: when path is not a string.
        ValueError: when the path is relative, is a root itself, sits outside
            every root, lies inside an excluded root, does not carry the
            processing folder name, is a symlink, or is not a directory (each
            names the reason).
    """
    if not isinstance(path, str):
        raise TypeError(f"path must be a string, got {type(path).__name__}")
    if not path.strip() or not os.path.isabs(path):
        raise ValueError(f"the folder to delete must be an absolute path, got {path!r}")
    if os.path.islink(path.rstrip("/")):
        raise ValueError(f"{path} is a symlink; only a real folder inside the Workbench can be deleted")
    hit = excluded_by(path, normalise_excludes(exclude_roots))
    if hit:
        raise ValueError(f"{path} lies inside {hit[0]} {hit[1]}, which the Workbench cleaner never touches")
    real = os.path.realpath(path)
    real_roots = [os.path.realpath(root) for root in _require_roots(roots)]
    inside = [root for root in real_roots if real != root and real.startswith(root.rstrip("/") + "/")]
    if not inside:
        raise ValueError(f"{path} is not inside a Workbench root ({', '.join(real_roots) or 'none configured'})")
    if not PROCESSING_FOLDER_NAME.match(os.path.basename(real)):
        raise ValueError(f"{path} is not a processing folder (its name is not {{SITE}}_{{T#}}_3D)")
    if not os.path.isdir(real):
        raise ValueError(f"{path} is not a directory")
    return real


def delete_folder(path, roots, is_live_fn: Callable, rmtree_fn: Callable = shutil.rmtree, *,
                  exclude_roots=()) -> dict:
    """Remove one processing folder from the Workbench, anchored, outside every excluded root and not live.

    Returns:
        {"deleted": real path, "bytes": size counted before the delete}.

    Raises:
        ValueError: from anchored(), or when a process holds the folder's lock.
        OSError: when the removal fails (names the folder).
    """
    real = anchored(path, roots, exclude_roots=exclude_roots)
    if is_live_fn({"processing_location": real}):
        raise ValueError(f"{real} is processing right now; deleting is blocked until the run stops.")
    size = folder_bytes(real)
    try:
        rmtree_fn(real)
    except OSError as exc:
        raise OSError(f"could not delete {real}: {exc}") from exc
    return {"deleted": real, "bytes": size}


def folder_bytes(path: str) -> int:
    """Bytes of every regular file under `path` (symlinks skipped); 0 when it cannot be read."""
    total = 0
    try:
        for root, _dirs, files in os.walk(path):
            for name in files:
                full = os.path.join(root, name)
                if not os.path.islink(full):
                    total += os.path.getsize(full)
    except OSError:
        return 0
    return total


def processing_log_row(path: str, shelf_path: str | None, readable_ids, initials: str, size_bytes: int,
                       now: Callable[[], str] | None = None, *, compared_with: str = "the Shelf copy") -> dict:
    """The processing_log row for one deletion, shaped over PROCESSING_LOG_COLUMNS.

    compared_with: the words for the copy the folder matched ("the working copy" for a
    build on the new places); the default keeps the old places' row exactly.
    """
    stamp = now() if now else datetime.now(AST).isoformat(timespec="seconds")
    ids = ", ".join(str(r) for r in readable_ids) or "no registry row"
    return {
        "timestamp": stamp, "module": LOG_MODULE, "origin": LOG_ORIGIN,
        "purpose": f"clean workbench by {initials}: {ids}", "status": LOG_STATUS, "duration_s": "",
        "source_uri": path, "destination_uri": shelf_path or "",
        "notes": f"local copy removed after a name-and-size match with {compared_with} ({size_bytes} bytes)",
    }


def append_processing_log(row: Mapping, log_path: str) -> None:
    """Append one row to the platform processing log under an exclusive flock (header when the file is new).

    Raises:
        OSError: when the log cannot be opened or written (names the path).
    """
    record = [str(row.get(col, "") or "").replace("\r", " ").replace("\n", " ") for col in PROCESSING_LOG_COLUMNS]
    buf = io.StringIO()
    csv.writer(buf).writerow(record)
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "a+", newline="", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                header = io.StringIO()
                csv.writer(header).writerow(PROCESSING_LOG_COLUMNS)
                fh.write(header.getvalue())
            fh.write(buf.getvalue())
    except (OSError, ValueError) as exc:
        # ValueError: a NUL byte in the path, which open() refuses before any OS call.
        raise OSError(f"could not append to the processing log at {log_path!r}: {exc}") from exc


# ---------------------------------------------------------------------------
# Builds on the new places (a batch record with layout_version 2)
# ---------------------------------------------------------------------------
#
# A Voyager 1 batch on the new places builds each transect in the one folder
# the path library names for it, <processing place>/voyager1/<batch folder>/
# <turn folder>/<SITE>_<T#>_3D, and deposits it as a working copy that the
# copies index records. A cleaner here removes such a folder only when it is
# exactly that folder: the name the driver gives the batch, the turn's own
# recorded folder, no link from the processing place down, one file system,
# and no place, stage, bench, move tool or other batch's folder. Everything
# else is refused with one sentence that names both folders.

LAYOUT_OLD_PLACES, LAYOUT_NEW_PLACES = 1, 2
LAYOUT_KEY = "layout_version"
VOYAGER1_STAGE = "voyager1"            # layout3d.LOCAL_STAGES: the Voyager 1 lane's stage folder
VOYAGER1_LANE = "voyager1"
LOCAL_PROCESSING_PLACE = "tear_processing"   # layout3d.LOCAL_PROCESSING
LOCAL_ANALYSIS_PLACE = "tear_analysis"       # layout3d.LOCAL_ANALYSIS
MOVE_TOOL_WORKDIR = "move3d"           # the move tool's work folder in the processing place
COPY_WHAT_WORKING = "working"          # registry.COPY_WHATS: the working copy of a transect
COPY_CURRENT = "current"
CHECK_MATCHED = "matched"
PROJECT_SUFFIX = "_3D"
# The driver's turn folder on the new places (driver/state.py LAYOUT2_TURN_FOLDER).
TURN_FOLDER = re.compile(r"^(?P<transect>[A-Za-z0-9]+_T[0-9]+)(?P<suffix>_turn[0-9]{3,})?\Z")
# The driver's Voyager 1 batch id: a stamp and at most one -2 to -9 suffix.
VOYAGER1_BATCH_ID = re.compile(r"^batch_(?P<stamp>[0-9]{8}-[0-9]{6})(?:-[2-9])?\Z")
BATCH_ID_STAMP = "%Y%m%d-%H%M%S"
FOLDER_NAMED_WITHIN = timedelta(minutes=1)   # the driver names the folder a moment after minting the id
DRIVER_DEFAULT_INITIALS = "LO"               # the driver's DEFAULT_INITIALS, for a batch that records none
READABLE_ID = re.compile(r"^(?P<site>[A-Za-z0-9]+)_(?P<transect>T[0-9]+)_(?P<token>[0-9]{4}(?:_pbl|ann))\Z")
STATUS_REFUSED = "refused"
STATUS_NO_WORKING_COPY = "no working copy on record"
WHY_NO_PLACES = ("The 3D places settings could not be read ({reason}); VICARIUS removes nothing of a build on "
                 "the new places until they can.")
NEW_STORE_ROW = ("The registry places {ids} in the {store} store of the new places ({location}), so this old "
                 "folder is not its copy; look at it by hand before removing anything.")
UNSAFE_ROW = ("The registry location of {ids} reads {location}, which cannot be read safely as a folder, so this "
              "old folder is not taken as its copy; look at it by hand before removing anything.")
# D1: what proves a local build on the new places may go (driver/state.py and driver/phase1_deposit.py).
TURN_DONE = "done"                     # the one status of a Voyager 1 turn that finished its deposit
# Batch statuses under which no engine works the batch; "running", "idle" and anything else are not proven.
SETTLED_BATCH_STATUSES = ("done", "paused", "stopped", "error", "scrapped")
TURN_RUNNING = "running"
# The note the driver writes on the working copy line it makes (phase1_deposit.record_working_copy).
DEPOSIT_NOTE = "deposited by batch {batch_id} turn {turn_id}"
NOTE_CLAUSE_SEPARATOR = "; "           # registry.retire_copy adds later notes after this
STATUS_UNREADABLE = "cannot be read, left alone"
UNREADABLE_RECORD = "The record of {batch_id} cannot be read ({reason}); its folders are left alone."
# D6: one batch record that cannot be read, or does not have the shape, holds every folder of both cleaners,
# because what it claims cannot be known.
BATCH_RECORD_NAME = "batch.json"          # <runs>/<batch id>/batch.json, as the driver writes it
BATCH_FOLDER_PREFIX = "batch_"
UNREADABLE_RECORD_KEY = "_unreadable_record"   # a reader's stand-in for a record file that did not read
STATUS_HELD = "held"
HOLD_ONE = ("The driver's batch record {name} cannot be read ({reason}), so nothing can be cleaned until it is "
            "readable or moved away by the owner.")
HOLD_MANY = ("The driver's batch records {name} ({reason}) and {more} more cannot be read, so nothing can be cleaned "
             "until they are readable or moved away by the owner.")
# The type each field of a turn must have when it is present (None allowed where the driver writes None).
TURN_TEXT_FIELDS = ("X", "Z", "deposit_dir", "transect_folder")
NOT_RECORD = "an entry that is not a record"


class NewPlacesRefused(ValueError):
    """A folder of a build on the new places is not provably the build's own; the message names both folders."""


class BatchUnreadable(NewPlacesRefused):
    """A batch record whose own values cannot be read (its id's time, its initials, its layout); its folders stay."""


class NoWorkingCopy(NewPlacesRefused):
    """The copies index gives no working copy line this turn wrote and its check matched."""


class UnsafeLocation:
    """What store_path_test answers for a location the path library refuses as unsafe text: inside no named store."""

    store = None

    def __bool__(self) -> bool:
        return True


UNSAFE_LOCATION = UnsafeLocation()


def store_name(found) -> str | None:
    """The store name of a store_path_test answer, or None for a location that cannot be read safely."""
    name = getattr(found, "store", None)
    return name if isinstance(name, str) and name.strip() else None


def layout_of(record) -> int:
    """The layout a batch or job record was made under: 1 when the key is absent or None, 2 for the integer 2.

    Raises:
        NewPlacesRefused: any other value (a hand-edited record), naming it.
    """
    value = record.get(LAYOUT_KEY) if isinstance(record, Mapping) else None
    if value is None:
        return LAYOUT_OLD_PLACES
    if isinstance(value, bool) or value not in (LAYOUT_OLD_PLACES, LAYOUT_NEW_PLACES):
        raise BatchUnreadable(f"The record {record.get('batch_id') or record.get('job_id') or '?'} names "
                              f"layout_version {value!r}; VICARIUS reads 1 (the old places) or 2 (the new places).")
    return value


def places_error_sentence(reason) -> str:
    """The refusal for unreadable places settings, with the reason as one clause."""
    return WHY_NO_PLACES.format(reason=str(reason or "unknown reason").rstrip(".") or "unknown reason")


def store_path_test(layout, settings) -> Callable[[str], object]:
    """A test `location -> StorePath or None` over the places settings (None: outside every store tree).

    A location the path library refuses as unsafe text answers UNSAFE_LOCATION,
    which is true, so no old-place cleaner takes it for a Shelf copy, and which
    names no store, so its sentence names the cell instead (store_name).
    """
    def test(location):
        text = str(location or "").strip()
        if not text:
            return None
        try:
            return layout.parse_store_path(settings, text)
        except (layout.LayoutError, TypeError, ValueError):
            return UNSAFE_LOCATION
    return test


def _norm(path: str) -> str:
    """A posix path with "." segments and repeated slashes folded (".." is refused before this is called)."""
    folded = os.path.normpath(path)
    return "/" + folded.lstrip("/") if folded.startswith("/") else folded


def _require_plain_path(path) -> str:
    """`path` as an absolute path with no "." or ".." part and no NUL; NewPlacesRefused otherwise."""
    if not isinstance(path, str):
        raise TypeError(f"path must be a string, got {type(path).__name__}")
    if not path.strip() or not os.path.isabs(path) or "\0" in path:
        raise NewPlacesRefused(f"The folder to remove must be an absolute path, got {path!r}.")
    if any(part in (".", "..") for part in path.split("/")):
        raise NewPlacesRefused(f"{path} carries a '.' or '..' part, so it cannot be shown to be a build's own folder.")
    return _norm(path)


def _local_root(settings, name: str) -> str | None:
    """The root of the local place `name` in the places settings, normalised, or None."""
    for place in getattr(settings, "places", ()) or ():
        if getattr(place, "name", None) == name and isinstance(getattr(place, "root", None), str) \
                and place.root.startswith("/"):
            return _norm(place.root)
    return None


def _type_word(value) -> str:
    """A value's JSON type in plain words, for a shape fault: "a number", "null", "a list"."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true or false"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, str):
        return "text"
    if isinstance(value, list):
        return "a list"
    return "an object" if isinstance(value, Mapping) else type(value).__name__


def _list_fault(where: str, value, item_is_text: bool) -> str:
    """'' when `value` is a list (of text when item_is_text, else of objects); else the clause naming `where`."""
    if not isinstance(value, list):
        return f"{where} is {_type_word(value)}, not a list"
    for index, item in enumerate(value):
        ok = isinstance(item, str) if item_is_text else isinstance(item, Mapping)
        if not ok:
            return f"{where}[{index}] is {_type_word(item)}, not {'text' if item_is_text else 'an object'}"
    return ""


def _deposit_set_fault(where: str, entries) -> str:
    """'' when a deposit_set is a list of objects whose readable_ids and processing_location have their types."""
    fault = _list_fault(f"{where}.deposit_set", entries, item_is_text=False)
    for index, entry in enumerate(entries if not fault else ()):
        at = f"{where}.deposit_set[{index}]"
        if "readable_ids" in entry:
            fault = _list_fault(f"{at}.readable_ids", entry["readable_ids"], item_is_text=True)
        location = entry.get("processing_location")
        if not fault and location is not None and not isinstance(location, str):
            fault = f"{at}.processing_location is {_type_word(location)}, not text"
        if fault:
            break
    return fault


def _turn_fault(index: int, turn) -> str:
    """'' when one turn has the shape the cleaners read; else the clause naming its first wrong field."""
    where = f"turns[{index}]"
    if not isinstance(turn, Mapping):
        return f"{where} is {_type_word(turn)}, not an object"
    select = turn.get("select")
    if select is not None and not isinstance(select, Mapping):
        return f"{where}.select is {_type_word(select)}, not an object"
    if isinstance(select, Mapping) and "ids" in select:
        fault = _list_fault(f"{where}.select.ids", select["ids"], item_is_text=True)
        if fault:
            return fault
    if "deposit_set" in turn:
        fault = _deposit_set_fault(where, turn["deposit_set"])
        if fault:
            return fault
    shelf = turn.get("shelf")
    if shelf is not None and not isinstance(shelf, Mapping):
        return f"{where}.shelf is {_type_word(shelf)}, not an object"
    for name, value in (shelf or {}).items():
        if not isinstance(name, str) or not isinstance(value, str):
            return f"{where}.shelf[{name!r}] is {_type_word(value)}, not text"
    for key in TURN_TEXT_FIELDS:
        if turn.get(key) is not None and not isinstance(turn[key], str):
            return f"{where}.{key} is {_type_word(turn[key])}, not text"
    if turn.get("copy_ids") is not None:
        return _list_fault(f"{where}.copy_ids", turn["copy_ids"], item_is_text=True)
    return ""


def batch_record_fault(record) -> str:
    """'' when a batch record has the shape every cleaner reads; else one clause naming the first wrong field.

    The shape: an object whose turns is a list of objects; in each turn, select an
    object (or null) whose ids, when present, is a list of text; deposit_set, when
    present, a list of objects whose readable_ids is a list of text and whose
    processing_location is text; shelf an object of text (or null); X, Z,
    deposit_dir and transect_folder text (or null); copy_ids a list of text (or null).

    Example:
        batch_record_fault({"turns": 7}) == "turns is a number, not a list"
    """
    if not isinstance(record, Mapping):
        return f"it is {_type_word(record)}, not an object"
    if "turns" not in record:
        return "it holds no turns"
    if not isinstance(record["turns"], list):
        return f"turns is {_type_word(record['turns'])}, not a list"
    for index, turn in enumerate(record["turns"]):
        fault = _turn_fault(index, turn)
        if fault:
            return fault
    return ""


def _unreadable_marker(path, reason) -> dict:
    """The stand-in a reader returns for a record file that did not read, naming the file and why."""
    return {UNREADABLE_RECORD_KEY: str(path), "error": str(reason).strip().rstrip(".") or "unknown reason"}


def read_batch_records(runs_dir, load: Callable) -> list:
    """Every batch record under `runs_dir` (<batch_*>/batch.json), each read with `load` and its shape checked.

    A record file that does not open, does not parse, is not an object or does not
    have the shape (batch_record_fault) comes back as a stand-in naming the file
    and why (UNREADABLE_RECORD_KEY), never dropped: what it claims cannot be
    known, so split_batch_records holds every folder while it is there. A link
    named batch.json that points nowhere is such a file too.

    Raises:
        OSError: `runs_dir` cannot be listed (naming it).
    """
    try:
        folders = sorted(entry for entry in os.listdir(runs_dir) if entry.startswith(BATCH_FOLDER_PREFIX))
    except OSError as exc:
        raise OSError(f"the driver's runs folder {runs_dir} cannot be listed: {exc}") from exc
    out = []
    for folder in folders:
        path = os.path.join(str(runs_dir), folder, BATCH_RECORD_NAME)
        if not os.path.lexists(path):
            continue        # a batch folder with no record names nothing
        try:
            record = load(path)
        except (OSError, ValueError, TypeError) as exc:
            out.append(_unreadable_marker(path, exc))
            continue
        fault = batch_record_fault(record)
        out.append(_unreadable_marker(path, fault) if fault else record)
    return out


def split_batch_records(items) -> tuple[list, list]:
    """(records, unreadable): the records with the shape, and [(name, why)] for every other item.

    `items` is what a reader gives (read_batch_records, or a seam a test sets): a stand-in
    names its file; a record without the shape is named by its batch id; anything else is
    an entry that is not a record.
    """
    records, unreadable = [], []
    for item in items or ():
        if isinstance(item, Mapping) and UNREADABLE_RECORD_KEY in item:
            unreadable.append((str(item[UNREADABLE_RECORD_KEY]), str(item.get("error") or "unknown reason")))
            continue
        fault = batch_record_fault(item)
        if not fault:
            records.append(item)
        elif isinstance(item, Mapping):
            unreadable.append((f"the record of {item.get('batch_id') or 'a batch'}", fault))
        else:
            unreadable.append((NOT_RECORD, fault))
    return records, unreadable


def hold_sentence(unreadable) -> str:
    """The one sentence that holds every folder while a batch record cannot be read; '' when none is unreadable."""
    if not unreadable:
        return ""
    name, reason = unreadable[0]
    if len(unreadable) == 1:
        return HOLD_ONE.format(name=name, reason=reason)
    return HOLD_MANY.format(name=name, reason=reason, more=len(unreadable) - 1)


def hold_rows(rows, sentence: str) -> list:
    """`rows` with every offered row withdrawn while `sentence` holds: deletable False, status held, no detail.

    A row that was not offered keeps its own status and detail; nothing changes when
    `sentence` is empty.
    """
    if not sentence:
        return list(rows or [])
    out = []
    for row in rows or []:
        if isinstance(row, dict) and row.get("deletable"):
            row = dict(row, deletable=False, status=STATUS_HELD, detail="")
        out.append(row)
    return out


def driver_tokens(batch: Mapping, upto: int | None = None) -> tuple[list, list]:
    """(pairs, tokens) from the select.ids of the first `upto` turns (all when None), as the driver names a batch folder."""
    pairs, tokens = [], []
    turns = batch.get("turns") if isinstance(batch.get("turns"), list) else []
    for turn in turns[:upto]:
        select = turn.get("select") if isinstance(turn, Mapping) and isinstance(turn.get("select"), Mapping) else {}
        for rid in select.get("ids") or []:
            match = READABLE_ID.match(rid) if isinstance(rid, str) else None
            if match is None:
                continue
            if (match["site"], match["transect"]) not in pairs:
                pairs.append((match["site"], match["transect"]))
            tokens.append(match["token"])
    return pairs, tokens


def _batch_start(batch_id: str) -> datetime:
    """The minute a Voyager 1 batch id was minted.

    Raises:
        BatchUnreadable: the id carries an impossible time (it passes VOYAGER1_BATCH_ID, so it is the driver's form).
    """
    minted = VOYAGER1_BATCH_ID.match(batch_id)
    try:
        return datetime.strptime(minted["stamp"], BATCH_ID_STAMP).replace(second=0)
    except (TypeError, ValueError) as exc:
        raise BatchUnreadable(UNREADABLE_RECORD.format(batch_id=batch_id, reason="its id carries an impossible "
                                                       "time")) from exc


def _driver_names(layout, batch: Mapping, started: datetime) -> list[str]:
    """Every name the driver may have given the batch: its id's minute or the next, over each prefix of its turns.

    The driver names the folder at Start from the turns of that moment, and turns added
    later (append_turns, a requeue) come after them, so the turns at Start are a prefix
    of the turns read now.

    Raises:
        BatchUnreadable: the initials, or a name even in the count form, are ones the path library refuses.
    """
    batch_id = str(batch.get("batch_id") or "")
    initials = batch.get("initials") or DRIVER_DEFAULT_INITIALS
    turns = batch.get("turns") if isinstance(batch.get("turns"), list) else []
    names = []
    for upto in range(1, len(turns) + 1):
        pairs, tokens = driver_tokens(batch, upto)
        if not pairs or not tokens:
            continue
        for minute in (started, started + FOLDER_NAMED_WITHIN):
            try:
                names.append(layout.batch_folder_name(minute, pairs, tokens, initials))
            except (layout.LayoutError, TypeError, ValueError) as exc:
                raise BatchUnreadable(UNREADABLE_RECORD.format(batch_id=batch_id,
                                                               reason=str(exc).rstrip("."))) from exc
    return names


def own_batch_folder_name(layout, batch: Mapping) -> str:
    """The batch's recorded folder name, when it is exactly one the driver gives this batch.

    The driver names the folder with layout3d.batch_folder_name(minute,
    pairs, tokens, initials) a moment after it mints the batch id, so the
    minute is the id's or the next one, over the turns of Start (_driver_names).

    Raises:
        BatchUnreadable: the record's own values cannot be read (an impossible time, refused initials).
        NewPlacesRefused: no name, not a Voyager 1 batch, no readable ids, or another name.
    """
    name, batch_id = batch.get("batch_folder"), str(batch.get("batch_id") or "")
    if not isinstance(name, str) or not name:
        raise NewPlacesRefused(f"The record of {batch_id or 'the batch'} names no batch folder.")
    if VOYAGER1_BATCH_ID.match(batch_id) is None or batch.get("lane") not in (None, VOYAGER1_LANE):
        raise NewPlacesRefused(f"{batch_id or 'The batch'} is not a Voyager 1 batch.")
    names = _driver_names(layout, batch, _batch_start(batch_id))
    if not names:
        raise NewPlacesRefused(f"The turns of {batch_id} name no readable id, so the driver named no folder for it.")
    if name not in names:
        raise NewPlacesRefused(f"The record of {batch_id} names the batch folder {name}, but the driver names it "
                               f"{names[-2]} from its turns (or {names[-1]} a minute on).")
    return name


def build_folder(layout, settings, batch: Mapping, turn: Mapping) -> str:
    """The one Voyager 1 processing folder of a turn of a batch on the new places, from the path library.

    It is <processing place>/voyager1/<batch folder>/<turn folder>/<SITE>_<T#>_3D, and the
    turn's recorded folder X must be exactly its parent.

    Raises:
        NewPlacesRefused: the batch or turn is not a Voyager 1 build on the new places, or the record's
            folder is not the one the places settings give (both named).
    """
    batch_id = str(batch.get("batch_id") or "?")
    if layout_of(batch) != LAYOUT_NEW_PLACES:
        raise NewPlacesRefused(f"{batch_id} is a batch on the old places.")
    name = own_batch_folder_name(layout, batch)
    if not isinstance(turn, Mapping) or turn.get("type") != "tcrmp3d" or turn.get("phase", 1) != 1:
        raise NewPlacesRefused(f"Turn {turn.get('id') if isinstance(turn, Mapping) else '?'} of {batch_id} is not a "
                               f"Voyager 1 build.")
    match = TURN_FOLDER.match(str(turn.get("transect_folder") or ""))
    if match is None:
        raise NewPlacesRefused(f"Turn {turn.get('id')} of {batch_id} records the folder "
                               f"{turn.get('transect_folder')!r}, which is not <SITE>_<T#>.")
    try:
        stage = layout.local_stage_folder(settings, VOYAGER1_STAGE, name, match["transect"]).path
    except (layout.LayoutError, TypeError, ValueError) as exc:
        raise NewPlacesRefused(f"The places settings give no folder for turn {turn.get('id')} of {batch_id}: "
                               f"{str(exc).rstrip('.')}.") from exc
    expected = _norm(stage + (match["suffix"] or ""))
    recorded = turn.get("X")
    if not isinstance(recorded, str) or "\0" in recorded or _norm(recorded) != expected:
        raise NewPlacesRefused(f"Turn {turn.get('id')} of {batch_id} records its folder as {recorded!r}, but the "
                               f"places settings give {expected}.")
    return posixpath.join(expected, match["transect"] + PROJECT_SUFFIX)


def _require_own_line(batch: Mapping, turn: Mapping, line: Mapping) -> None:
    """The copies index line is the one this turn wrote at its deposit: its batch and turn, season set and copy id.

    Raises:
        NoWorkingCopy: naming the field that differs (a line of an earlier batch, of another turn or season,
            or one whose copy id the turn never recorded), or a field missing on either side.
    """
    batch_id, turn_id, copy_id = str(batch.get("batch_id") or "?"), turn.get("id"), line.get("copy_id")
    own_note = DEPOSIT_NOTE.format(batch_id=batch_id, turn_id=turn_id)
    note = str(line.get("note") or "").split(NOTE_CLAUSE_SEPARATOR, 1)[0].strip()
    if note != own_note:
        raise NoWorkingCopy(f"The working copy line {copy_id or '(no copy id)'} of the copies index reads "
                            f"{note or 'no note'!r}, not {own_note!r}, so it is not the line turn {turn_id} of "
                            f"{batch_id} wrote; nothing of it is removed.")
    recorded_ids = turn.get("copy_ids")
    if not isinstance(copy_id, str) or not copy_id or not isinstance(recorded_ids, list) \
            or copy_id not in recorded_ids:
        raise NoWorkingCopy(f"Turn {turn_id} of {batch_id} recorded the copy ids {recorded_ids!r} at its deposit, "
                            f"not {copy_id!r}, which the copies index gives; nothing of it is removed.")
    seasons, own = line.get("season_set"), turn.get("season_set")
    if not isinstance(own, str) or not own or seasons != own:
        raise NoWorkingCopy(f"The working copy line {copy_id} is for the seasons {seasons!r}, but turn {turn_id} of "
                            f"{batch_id} deposited the seasons {own!r}; nothing of it is removed.")


def require_settled(batch: Mapping, turn: Mapping) -> None:
    """The turn is done with its own deposit check passed, and its batch is not at work.

    Raises:
        NewPlacesRefused: one sentence naming what failed: the turn's status, its deposit check
            (turn["verify"]["deposit"], strict, for <SITE>_<T#>_3D, as the driver's
            phase1_deposit._passed_check reads it), the batch's status, or another turn running.
    """
    batch_id, turn_id = str(batch.get("batch_id") or "?"), turn.get("id")
    status = turn.get("status")
    if status != TURN_DONE:
        raise NewPlacesRefused(f"Turn {turn_id} of {batch_id} is {status!r}, not done, so its folder stays.")
    label = TURN_FOLDER.match(str(turn.get("transect_folder") or ""))
    name = (label["transect"] + PROJECT_SUFFIX) if label else ""
    verify = turn.get("verify") if isinstance(turn.get("verify"), Mapping) else {}
    check = verify.get("deposit") if isinstance(verify.get("deposit"), Mapping) else {}
    per = check.get("per_folder") if isinstance(check.get("per_folder"), Mapping) else {}
    own = per.get(name) if isinstance(per.get(name), Mapping) else {}
    shelf = turn.get("shelf") if isinstance(turn.get("shelf"), Mapping) else {}
    if not (check.get("passed") is True and own.get("passed") is True and name in shelf):
        raise NewPlacesRefused(f"Turn {turn_id} of {batch_id} records no passed checksum check of its deposit of "
                               f"{name or 'its folder'}, so its folder stays.")
    batch_status = batch.get("status")
    if not isinstance(batch_status, str) or batch_status not in SETTLED_BATCH_STATUSES:
        raise NewPlacesRefused(f"{batch_id} reads {batch_status!r}, not done, paused, stopped, error or scrapped, so "
                               f"the batch may be running and its folders stay.")
    for other in batch.get("turns") if isinstance(batch.get("turns"), list) else ():
        if isinstance(other, Mapping) and other.get("status") == TURN_RUNNING:
            raise NewPlacesRefused(f"Turn {other.get('id')} of {batch_id} reads running, so the batch may be at work "
                                   f"and its folders stay.")


def _recorded_folder(turn: Mapping) -> str:
    """The processing folder a turn records (its X joined with <SITE>_<T#>_3D), normalised, or ""."""
    match = TURN_FOLDER.match(str(turn.get("transect_folder") or ""))
    base = turn.get("X")
    if match is None or not isinstance(base, str) or not base.startswith("/") or "\0" in base:
        return ""
    return _norm(posixpath.join(base, match["transect"] + PROJECT_SUFFIX))


def _same_path(value, path: str) -> bool:
    """True when `value` is text naming `path` once "." parts and doubled slashes are folded."""
    return isinstance(value, str) and value.startswith("/") and "\0" not in value and _norm(value) == path


def _local_claim(other: Mapping, folder: str) -> str:
    """The field of another turn that names this local folder ("X", "deposit_set"), or ''."""
    if _recorded_folder(other) == folder:
        return "X"
    entries = other.get("deposit_set") if isinstance(other.get("deposit_set"), list) else []
    if any(isinstance(e, Mapping) and _same_path(e.get("processing_location"), folder) for e in entries):
        return "deposit_set processing_location"
    return ""


def _working_claim(other: Mapping, working: str, own_copy_ids) -> str:
    """The field of another turn that names this working copy at any stage of its deposit, or ''.

    The driver writes deposit_dir and Z (the transect folder on the working place, the
    working copy's parent) at its sizing step, shelf (the working copy itself) once the
    copy has finished, and copy_ids (the copies index lines it wrote or took back).
    """
    parent = posixpath.dirname(working)
    for key in ("deposit_dir", "Z"):
        if _same_path(other.get(key), parent) or _same_path(other.get(key), working):
            return key
    shelf = other.get("shelf") if isinstance(other.get("shelf"), Mapping) else {}
    if any(_same_path(value, working) for value in shelf.values()):
        return "shelf"
    ids = other.get("copy_ids") if isinstance(other.get("copy_ids"), list) else []
    if any(isinstance(cid, str) and cid in own_copy_ids for cid in ids):
        return "copy_ids"
    return ""


def claimed_elsewhere(batch: Mapping, turn: Mapping, batches, folder: str, working: str) -> str | None:
    """A refusal when another turn of any batch record names this local folder or this working copy; None otherwise.

    The working copy counts as named at every stage of the other turn's deposit:
    chosen (deposit_dir, Z), copying, copied (shelf), failed or paused, and through a
    copy id this turn also recorded; the sentence names the other batch, turn and field.
    """
    own_copy_ids = {c for c in turn.get("copy_ids") or [] if isinstance(c, str)} \
        if isinstance(turn.get("copy_ids"), list) else set()
    for other_batch in batches or ():
        if not isinstance(other_batch, Mapping):
            continue
        turns = other_batch.get("turns") if isinstance(other_batch.get("turns"), list) else []
        for other in turns:
            if not isinstance(other, Mapping) or (other_batch is batch and other is turn):
                continue
            who = f"turn {other.get('id')} of {other_batch.get('batch_id') or '?'}"
            field = _local_claim(other, folder)
            if field:
                return (f"{folder} is also recorded by {who} (its {field}), so it cannot be shown to be this turn's "
                        f"own; it stays.")
            field = _working_claim(other, working, own_copy_ids)
            if field:
                return (f"{who} names the working copy {working} (its {field}, at status "
                        f"{other.get('status')!r}), so it cannot be shown to hold this turn's build; {folder} stays.")
    return None


def working_copy_of(layout, settings, copies, batch: Mapping, turn: Mapping) -> str:
    """The server folder of the turn's working copy, from the one current, matched copies index line it wrote.

    The line must be a "working" line of the turn's transect on the place the turn deposited
    to, at the project folder the path library names there, it must be the folder the
    turn recorded for its deposit, and it must be the line this turn wrote: its note names
    this batch and turn, its copy id is one the turn recorded, its season set is the turn's.

    Raises:
        NewPlacesRefused: the place the turn deposited to is not a working place.
        NoWorkingCopy: no such line, more than one, a line not matched, a line another batch, turn
            or season wrote, or a turn whose recorded deposit is not that folder (both named).
    """
    label = TURN_FOLDER.match(str(turn.get("transect_folder") or ""))
    if label is None:
        raise NewPlacesRefused(f"Turn {turn.get('id')} names no transect folder.")
    transect = label["transect"]
    site, number = transect.split("_", 1)
    place_name = turn.get("deposit_place")
    try:
        place = layout.place_named(settings, str(place_name or ""))
        relative = layout.working_project_folder(place, transect).relative
    except (layout.LayoutError, TypeError, ValueError) as exc:
        raise NewPlacesRefused(f"Turn {turn.get('id')} of {batch.get('batch_id')} deposited to {place_name!r}, which "
                               f"the places settings do not hold as a working place: {str(exc).rstrip('.')}.") from exc
    lines = []
    for line in copies or ():
        if not isinstance(line, Mapping) or line.get("what") != COPY_WHAT_WORKING:
            continue
        if line.get("status") != COPY_CURRENT or (line.get("site"), line.get("transect")) != (site, number):
            continue
        try:
            located = layout.resolve_copy(settings, line)
        except (layout.LayoutError, TypeError, ValueError):
            continue
        if located.place.name == place.name and located.relative == relative:
            lines.append((line, located))
    expected = posixpath.join(place.root, relative) if place.root else relative
    if len(lines) != 1:
        raise NoWorkingCopy(f"The copies index holds {len(lines)} current working copy lines for {transect} at "
                            f"{expected}; exactly one is needed.")
    line, located = lines[0]
    if line.get("check_state") != CHECK_MATCHED:
        raise NoWorkingCopy(f"The working copy {located.path} reads {line.get('check_state')!r} in the copies "
                            f"index, not matched.")
    shelf = turn.get("shelf") if isinstance(turn.get("shelf"), Mapping) else {}
    recorded = shelf.get(transect + PROJECT_SUFFIX)
    if not isinstance(recorded, str) or "\0" in recorded or _norm(recorded) != _norm(located.path):
        raise NoWorkingCopy(f"Turn {turn.get('id')} of {batch.get('batch_id')} records its deposit as "
                            f"{recorded!r}, but the copies index gives {located.path}.")
    _require_own_line(batch, turn, line)
    return _norm(located.path)


def first_link(top: str, path: str) -> str | None:
    """The first folder from `top` down to `path` (both included) that is a link; None when there is none.

    A `path` outside `top` answers `path` itself, so the caller refuses it.
    """
    if not _inside(path, top):
        return path
    current = top
    if os.path.islink(current):
        return current
    for part in [p for p in path[len(top):].split("/") if p]:
        current = posixpath.join(current, part)
        if os.path.islink(current):
            return current
    return None


def new_places_exclusions(layout, settings) -> list[tuple[str, str]]:
    """[(label, folder)] a cleaner never removes anything in for a build on the new places.

    The move tool's work folder, every manual edit bench (old and new), the other stage
    folders of the processing place, and the analysis place.
    """
    out = []
    top = _local_root(settings, LOCAL_PROCESSING_PLACE)
    if top:
        out.append(("the move tool's work folder", posixpath.join(top, MOVE_TOOL_WORKDIR)))
    out += [("a manual edit bench", _norm(root)) for root in layout.edit_bench_roots(settings)]
    out += [(f"the {stage} stage folder", _norm(layout.local_stage_folder(settings, stage).path))
            for stage in layout.LOCAL_STAGES if stage != VOYAGER1_STAGE]
    analysis = _local_root(settings, LOCAL_ANALYSIS_PLACE)
    if analysis:
        out.append(("the analysis place", analysis))
    return out


def _forbidden_reason(layout, settings, folder: str) -> str | None:
    """A refusal sentence when `folder` is a place or stage folder itself, or lies in an excluded folder."""
    for label, root in new_places_exclusions(layout, settings):
        if _inside(folder, root):
            return f"{folder} lies in {label} {root}, where this cleaner never removes anything."
    if layout.is_on_edit_bench(settings, folder):
        return f"{folder} lies on a manual edit bench, where this cleaner never removes anything."
    roots = [r for r in (_local_root(settings, n) for n in (LOCAL_PROCESSING_PLACE, LOCAL_ANALYSIS_PLACE)) if r]
    roots += [_norm(layout.local_stage_folder(settings, s).path) for s in layout.LOCAL_STAGES]
    if folder in roots:
        return f"{folder} is a place or stage folder itself, which this cleaner never removes."
    return None


def _shared_batch_folder(batch: Mapping, batches) -> str | None:
    """The id of another batch record that names the same batch folder, or None."""
    name, own = batch.get("batch_folder"), batch.get("batch_id")
    for other in batches or ():
        if isinstance(other, Mapping) and other is not batch and other.get("batch_id") != own \
                and other.get("batch_folder") == name:
            return str(other.get("batch_id") or "?")
    return None


def _device_of(path: str) -> int:
    """The device number of `path` itself (a link is not followed)."""
    return os.lstat(path).st_dev


def anchored_new_build(path, layout, settings, batch: Mapping, turn: Mapping, batches=()) -> str:
    """The folder a cleaner may remove for one turn of a batch on the new places, or NewPlacesRefused naming both.

    `path` must be exactly build_folder(...) of this batch and turn; no other batch record may
    name the same batch folder (two batches of one minute and one name); it is no place,
    stage, bench, move tool or analysis folder; no folder from the processing place down to
    it is a link; it is a real directory on the processing place's own file system.
    """
    if settings is None:
        raise NewPlacesRefused(places_error_sentence("no settings were given"))
    asked = _require_plain_path(path)
    expected = build_folder(layout, settings, batch, turn)
    if asked != expected:
        raise NewPlacesRefused(f"{asked} is not the folder the places settings give turn {turn.get('id')} of "
                               f"{batch.get('batch_id')}, which is {expected}; nothing was removed.")
    other = _shared_batch_folder(batch, batches)
    if other:
        raise NewPlacesRefused(f"{expected} is also the folder of batch {other}, so it cannot be shown to be "
                               f"{batch.get('batch_id')}'s own; nothing was removed.")
    why = _forbidden_reason(layout, settings, expected)
    if why:
        raise NewPlacesRefused(why)
    top = _local_root(settings, LOCAL_PROCESSING_PLACE)
    if not top:
        raise NewPlacesRefused(f"The places settings name no {LOCAL_PROCESSING_PLACE} place, so {expected} cannot "
                               f"be anchored; nothing was removed.")
    link = first_link(top, expected)
    if link is not None:
        raise NewPlacesRefused(f"{link} is a link, so {asked} cannot be shown to be {expected}; nothing was removed.")
    if not os.path.isdir(expected):
        raise NewPlacesRefused(f"{expected} is not a folder on this machine.")
    if _device_of(expected) != _device_of(top):
        raise NewPlacesRefused(f"{expected} is on another file system than the processing place {top}; "
                               f"nothing was removed.")
    if os.path.realpath(expected) != expected:
        raise NewPlacesRefused(f"{asked} resolves to {os.path.realpath(expected)}, not {expected}; nothing was removed.")
    return expected


def crossing_point(folder: str) -> str | None:
    """The first folder under `folder` on another file system (a mount point), or None; links are not followed."""
    device = _device_of(folder)
    for root, dirs, _files in os.walk(folder, onerror=None, followlinks=False):
        for name in dirs:
            full = os.path.join(root, name)
            try:
                if not os.path.islink(full) and _device_of(full) != device:
                    return full
            except OSError:
                return full
    return None


def _new_plan(batch: Mapping, turn: Mapping, path: str) -> dict:
    """The plan skeleton of one folder of a build on the new places (the plan_folder keys, plus its record)."""
    ids = [str(rid) for entry in (turn.get("deposit_set") or []) if isinstance(entry, Mapping)
           for rid in (entry.get("readable_ids") or [])]
    return {"path": path, "name": os.path.basename(path.rstrip("/")), "readable_ids": ids,
            "shelf_path": None, "working_copy": None, "status": "", "mismatches": [], "files": 0, "bytes": 0,
            "deletable": False, "detail": "", "layout_version": LAYOUT_NEW_PLACES,
            "batch_id": str(batch.get("batch_id") or ""), "turn_id": turn.get("id")}


def _turns_on_new_places(batch: Mapping):
    """The Voyager 1 turns of a batch record that carry a folder on the new places."""
    for turn in batch.get("turns") or []:
        if isinstance(turn, Mapping) and turn.get("type") == "tcrmp3d" and turn.get("phase", 1) == 1 \
                and turn.get("transect_folder"):
            yield turn


def _recorded_text(turn: Mapping) -> str:
    """The turn's recorded processing folder as text, for a refusal line."""
    match = TURN_FOLDER.match(str(turn.get("transect_folder") or ""))
    base = str(turn.get("X") or "")
    return posixpath.join(base, match["transect"] + PROJECT_SUFFIX) if match and base else base


def plan_new_build(layout, settings, batch: Mapping, turn: Mapping, batches, copies, local_snapshot_fn: Callable,
                   remote_snapshot_fn: Callable, is_live_fn: Callable, *, places_error: str = "") -> dict | None:
    """What a cleaner knows about one turn's folder on the new places, or None when that folder is not on disk.

    The local folder is compared by name and size with the working copy the copies index
    gives; it may go only when the two are identical. Unreadable settings refuse every
    such folder (never a fall back to the old places).
    """
    recorded = _recorded_text(turn)
    plan_ = _new_plan(batch, turn, recorded)
    if settings is None:
        plan_.update(status=STATUS_REFUSED, detail=places_error_sentence(places_error))
        return plan_
    try:
        expected = build_folder(layout, settings, batch, turn)
    except BatchUnreadable as exc:
        plan_.update(status=STATUS_UNREADABLE, detail=str(exc))
        return plan_
    except NewPlacesRefused as exc:
        plan_.update(status=STATUS_REFUSED, detail=str(exc))
        return plan_
    plan_.update(path=expected, name=os.path.basename(expected))
    if not os.path.lexists(expected):
        return None
    try:
        anchored_new_build(expected, layout, settings, batch, turn, batches)
        require_settled(batch, turn)
        working = working_copy_of(layout, settings, copies, batch, turn)
        why = claimed_elsewhere(batch, turn, batches, expected, working)
        if why:
            raise NewPlacesRefused(why)
    except NoWorkingCopy as exc:
        plan_.update(status=STATUS_NO_WORKING_COPY, detail=str(exc))
        return plan_
    except NewPlacesRefused as exc:
        plan_.update(status=STATUS_REFUSED, detail=str(exc))
        return plan_
    plan_.update(shelf_path=working, working_copy=working)
    if is_live_fn({"processing_location": expected}):
        plan_.update(status=STATUS_LIVE, detail="A process holds this folder's lock; wait for it to finish.")
        return plan_
    try:
        result = compare_snapshots(local_snapshot_fn(expected), remote_snapshot_fn(working))
    except Exception as exc:  # noqa: BLE001  (an ssh or disk failure is a line in the table, not a crash)
        plan_.update(status=STATUS_ERROR, detail=f"Could not compare the two copies: {exc}")
        return plan_
    plan_.update(mismatches=result["mismatches"], files=result["files"], bytes=result["bytes"],
                 status=STATUS_IDENTICAL if result["identical"] else STATUS_DIFFERS, deletable=result["identical"])
    plan_["detail"] = ("The working copy matches file for file; the local copy can go."
                       if result["identical"] else f"{len(result['mismatches'])} difference(s); keep the local copy.")
    return plan_


def plan_new_builds(layout, settings, batches, copies, local_snapshot_fn: Callable, remote_snapshot_fn: Callable,
                    is_live_fn: Callable, *, places_error: str = "") -> dict:
    """One plan per folder on disk of every Voyager 1 batch on the new places, and a sentence per unreadable record.

    While any record cannot be read or does not have the shape (split_batch_records),
    every folder is still listed but none is offered, and the one hold sentence leads
    the problems: what that record claims cannot be known.

    Returns:
        {"folders": [plan_new_build dicts], "problems": [sentences]}.
    """
    batches, held = split_batch_records(batches)
    folders, problems, unreadable = [], [], []
    for batch in batches:
        try:
            if layout_of(batch) != LAYOUT_NEW_PLACES or batch.get("lane") not in (None, VOYAGER1_LANE):
                continue
            if settings is not None:
                own_batch_folder_name(layout, batch)
        except BatchUnreadable as exc:
            unreadable.append((batch, str(exc)))
            continue
        except NewPlacesRefused:
            pass    # a name that is not the driver's: each turn's row says so
        for turn in _turns_on_new_places(batch):
            found = plan_new_build(layout, settings, batch, turn, batches, copies, local_snapshot_fn,
                                   remote_snapshot_fn, is_live_fn, places_error=places_error)
            if found is not None:
                folders.append(found)
    listed = {f["path"] for f in folders}
    for batch, why in unreadable:
        rows = [row for row in _left_alone(layout, settings, batch, why) if row["path"] not in listed]
        folders += rows
        if not rows:    # each unreadable record is named once: on its folders' rows, or in one problem line
            problems.append(why)
    folders.sort(key=lambda f: f["path"])
    hold = hold_sentence(held)
    return {"folders": hold_rows(folders, hold), "problems": ([hold] if hold else []) + problems}


def _left_alone(layout, settings, batch: Mapping, why: str) -> list[dict]:
    """A row per folder on disk, inside the Voyager 1 stage, of a batch record that cannot be read: never deletable."""
    if settings is None:
        return []
    try:
        stage = _norm(layout.local_stage_folder(settings, VOYAGER1_STAGE).path)
    except (layout.LayoutError, TypeError, ValueError):
        return []
    rows = []
    for turn in batch.get("turns") if isinstance(batch.get("turns"), list) else ():
        if not isinstance(turn, Mapping):
            continue
        folder = _recorded_folder(turn)
        if folder and _inside(folder, stage) and os.path.lexists(folder):
            row = _new_plan(batch, turn, folder)
            row.update(status=STATUS_UNREADABLE, detail=why)
            rows.append(row)
    return rows


def turn_for_folder(layout, settings, path, batches) -> tuple[Mapping, Mapping]:
    """(batch, turn) of the batch on the new places whose build folder is exactly `path`.

    Raises:
        NewPlacesRefused: a batch record cannot be read or does not have the shape (the hold
            sentence), or no batch, or more than one, gives this folder (each named).
    """
    if settings is None:
        raise NewPlacesRefused(places_error_sentence("no settings were given"))
    asked = _require_plain_path(path)
    batches, held = split_batch_records(batches)
    if held:
        raise NewPlacesRefused(hold_sentence(held))
    found = []
    for batch in batches:
        try:
            if layout_of(batch) != LAYOUT_NEW_PLACES:
                continue
        except NewPlacesRefused:
            continue
        for turn in _turns_on_new_places(batch):
            try:
                if build_folder(layout, settings, batch, turn) == asked:
                    found.append((batch, turn))
            except NewPlacesRefused:
                continue
    if len(found) != 1:
        names = ", ".join(f"{b.get('batch_id')} turn {t.get('id')}" for b, t in found) or "none"
        raise NewPlacesRefused(f"{asked} is the build folder of {len(found)} turns on the new places ({names}); "
                               f"exactly one is needed, so nothing was removed.")
    return found[0]


def delete_new_build(path, layout, settings, batches, copies, local_snapshot_fn: Callable,
                     remote_snapshot_fn: Callable, is_live_fn: Callable, rmtree_fn: Callable = shutil.rmtree) -> dict:
    """Remove one Voyager 1 folder of a build on the new places, after its comparison is redone.

    Returns:
        {"deleted", "bytes", "working_copy", "plan"}.
    Raises:
        NewPlacesRefused: the folder is not provably the build's own, or not identical to its working copy.
        ValueError: a process holds its lock.
        OSError: the removal fails (names the folder).
    """
    batch, turn = turn_for_folder(layout, settings, path, batches)
    found = plan_new_build(layout, settings, batch, turn, batches, copies, local_snapshot_fn, remote_snapshot_fn,
                           is_live_fn)
    if found is None or not found["deletable"]:
        raise NewPlacesRefused(f"{path} is not deletable: {found['detail'] if found else 'it is not on this machine'}")
    real = anchored_new_build(path, layout, settings, batch, turn, batches)
    crossing = crossing_point(real)
    if crossing:
        raise NewPlacesRefused(f"{crossing} inside {real} is on another file system; nothing was removed.")
    if is_live_fn({"processing_location": real}):
        raise ValueError(f"{real} is processing right now; deleting is blocked until the run stops.")
    size = folder_bytes(real)
    try:
        rmtree_fn(real)
    except OSError as exc:
        raise OSError(f"could not delete {real}: {exc}") from exc
    return {"deleted": real, "bytes": size, "working_copy": found["working_copy"], "plan": found}


__all__ = [
    "PROCESSING_FOLDER_NAME", "LOCK_NAME", "MAX_WALK_DEPTH", "MAX_WALK_ENTRIES", "STATUS_IDENTICAL", "STATUS_DIFFERS",
    "STATUS_NO_ROW", "STATUS_NOT_SHELVED", "STATUS_LIVE", "STATUS_ERROR", "PROCESSING_LOG_COLUMNS",
    "EXCLUDED_LABEL", "normalise_excludes", "excluded_by", "split_location", "find_processing_folders", "rows_for_folder", "shelf_path_for", "compare_snapshots",
    "plan_folder", "plan", "anchored", "delete_folder", "folder_bytes", "processing_log_row",
    "append_processing_log", "LAYOUT_NEW_PLACES", "STATUS_REFUSED", "STATUS_NO_WORKING_COPY", "NewPlacesRefused",
    "layout_of", "places_error_sentence", "store_path_test", "own_batch_folder_name", "build_folder",
    "working_copy_of", "anchored_new_build", "plan_new_build", "plan_new_builds", "turn_for_folder",
    "delete_new_build", "new_places_exclusions", "crossing_point", "rows_on_new_places", "BatchUnreadable",
    "NoWorkingCopy", "STATUS_UNREADABLE", "UNSAFE_LOCATION", "store_name", "require_settled", "claimed_elsewhere",
    "batch_record_fault", "read_batch_records", "split_batch_records", "hold_sentence", "hold_rows", "STATUS_HELD",
    "UNREADABLE_RECORD_KEY",
]
