#!/usr/bin/env python3
"""
Module: voyagertools/clean_voyager2_stage.py
Purpose: The Voyager 2 stage part of the clean workbench tool (program D
         Amendment 1, A1.12 item 21): find the copies a Voyager 2 turn left
         on the Voyager 2 stage, decide which may go, and delete one,
         anchored inside the stage, with one processing_log row per deletion.
         A working copy ({SITE}_{T#}_3D, the pulled processing folder that
         Voyager 2 opened and saved) never matches the Shelf, so it may go
         once the turn's deposit verified: every row it served reads step 2
         complete, the Shelf output location with its verified stamp and the
         Shelf processing location, and no turn reserves the transect. An
         output folder ({SITE}_{T#}_3doutput) may go only when it matches
         its Shelf copy file for file by name and size.
         T20261104-165238 adds orphan_entries/remove_orphan: every top-level
         item on the stage no current batch record owns (a batch_v2_<stamp>
         folder whose own runs/<id>/batch.json is gone, a Voyager 2 test
         run's own test_<stamp> folder, or a loose file or folder), listed
         with its size and, for a test run, whether its Shelf copy still
         exists, for an admin to review and remove by hand; VICARIUS never
         removes one of these on its own.
Inputs:  the Voyager 2 stage root (nas.yaml defaults.voyager2_stage_root, read
         by the caller), registry rows, a facts reader (registry.fact_sections),
         a local and a remote snapshot function (the clean_workbench shapes), a
         liveness probe (registry.run_is_live), an rmtree function, and, for
         orphan_entries, the batch ids runs/ currently carries a batch.json for,
         and a Shelf existence probe (remote.path_kind, read-only).
Outputs: plans as plain dicts, deletions on disk, processing_log rows.
"""
from __future__ import annotations

import os
import re
import shutil
from collections.abc import Callable, Mapping
from datetime import datetime

from . import clean_workbench as cw

OUTPUT_FOLDER_NAME = re.compile(r"^[A-Za-z0-9]+_T[0-9]+_3doutput\Z")
TEST_FOLDER_NAME = re.compile(r"^test_\d{8}-\d{6}\Z")
PROCESSING_SUFFIX = "_3D"
# <stage>/<batch_v2_stamp>/turnNNN/<folder> is three levels down; a test copy
# sits at <stage>/test_<stamp>/<folder>.
MAX_WALK_DEPTH = 3
KIND_WORKING_COPY = "working copy"
KIND_OUTPUT = "output folder"
STEP2_COMPLETE = "complete"
FACT_SECTION = "voyager2"
RESERVED_KEY = "reserved_by"
STATUS_TEST_COPY = "test run copy"
STATUS_RESERVED = "reserved by a Voyager 2 turn"
STATUS_NOT_DEPOSITED = "not deposited yet"
STATUS_DEPOSITED = "deposited and verified"
PLACE_WORDS = "Voyager 2 stage"

# -- orphans: top-level stage items no current batch record owns (T20261104-165238) -----------
BATCH_FOLDER_NAME = re.compile(r"^batch_v2_\d{8}-\d{6}(-[2-9])?\Z")
ORPHAN_BATCH = "orphaned batch folder"      # a batch_v2_<stamp> folder with no runs/<id>/batch.json
ORPHAN_TEST_RUN = "test run"                # a Voyager 2 test run's own test_<stamp> folder
ORPHAN_LOOSE = "loose item"                 # anything else: not a batch, a test run, named like a copy
TEST_RUN_FACT_SECTION = "voyager2_test"
TEST_RUN_SHELF_KEY = "output_shelf"
SHELF_PRESENT_KINDS = ("dir",)              # remote.path_kind values that count as "still there"


def _require_stage(stage_root) -> str:
    """The stage root as an absolute path without a trailing slash."""
    if not isinstance(stage_root, str):
        raise TypeError(f"the Voyager 2 stage must be a path string, got {type(stage_root).__name__}")
    if not stage_root.strip() or not os.path.isabs(stage_root):
        raise ValueError(f"the Voyager 2 stage must be an absolute path, got {stage_root!r}")
    return stage_root.rstrip("/") or "/"


def _kind_of(name: str) -> str | None:
    """KIND_WORKING_COPY, KIND_OUTPUT or None for a folder name."""
    if cw.PROCESSING_FOLDER_NAME.match(name):
        return KIND_WORKING_COPY
    if OUTPUT_FOLDER_NAME.match(name):
        return KIND_OUTPUT
    return None


def _is_test_path(path: str, stage_root: str) -> bool:
    """True when the first folder under the stage is a test run folder test_<YYYYMMDD-HHMMSS>."""
    rel = os.path.relpath(os.path.normpath(path), stage_root)
    return bool(TEST_FOLDER_NAME.match(rel.split(os.sep, 1)[0]))


def find_stage_folders(stage_root, listdir: Callable = os.listdir, isdir: Callable = os.path.isdir,
                       islink: Callable = os.path.islink) -> dict:
    """Every working copy and output folder on the Voyager 2 stage, at most MAX_WALK_DEPTH levels down.

    The walk never enters a found folder, skips hidden names and symlinked
    directories, and stops after clean_workbench.MAX_WALK_ENTRIES entries.

    Returns:
        {"folders": [{"path", "name", "kind", "test"}] sorted by path, "problems": [sentences]}.
    """
    root = _require_stage(stage_root)
    folders, problems = [], []
    if not isdir(root):
        return {"folders": [], "problems": [f"The Voyager 2 stage {root} does not exist or is not a directory."]}
    budget = [cw.MAX_WALK_ENTRIES]
    pending = [(root, 0)]
    while pending and budget[0] > 0:
        folder, depth = pending.pop()
        try:
            names = sorted(listdir(folder))
        except OSError as exc:
            problems.append(f"Could not list {folder}: {exc}.")
            continue
        for name in names:
            budget[0] -= 1
            if budget[0] <= 0:
                problems.append(f"Stopped after {cw.MAX_WALK_ENTRIES} entries under {root}; the tree is too large.")
                break
            path = os.path.join(folder, name)
            if name.startswith(".") or islink(path) or not isdir(path):
                continue
            kind = _kind_of(name)
            if kind:
                folders.append({"path": path, "name": name, "kind": kind, "test": _is_test_path(path, root)})
            elif depth + 1 < MAX_WALK_DEPTH:
                pending.append((path, depth + 1))
    folders.sort(key=lambda f: f["path"])
    return {"folders": folders, "problems": problems}


def _text(row: Mapping, column: str) -> str:
    """A row cell as stripped text."""
    value = row.get(column)
    return "" if value is None else str(value).strip()


def _reservation(rows, facts_fn: Callable) -> str:
    """The first Voyager 2 reservation owner any row carries, or ""."""
    for row in rows:
        facts = facts_fn(_text(row, "readable_id")) or {}
        value = ((facts.get(FACT_SECTION) or {}).get(RESERVED_KEY) or {}).get("value")
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def rows_for_output(name: str, rows) -> list[dict]:
    """The registry rows that name this output folder: by output_folder, or by the last segment of output_location."""
    matched = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        _host, location = cw.split_location(row.get("output_location"))
        if _text(row, "output_folder") == name or os.path.basename(location.rstrip("/")) == name:
            matched.append(dict(row))
    return matched


def shelf_output_for(rows) -> str | None:
    """The one Shelf output path every row with an output location agrees on, or None."""
    paths, local = set(), False
    for row in rows:
        host, path = cw.split_location(row.get("output_location"))
        if host and path:
            paths.add(path)
        elif path:
            local = True
    return paths.pop() if len(paths) == 1 and not local else None


def deposit_gap(row: Mapping) -> str:
    """Why this row's Voyager 2 turn has not deposited and verified yet, or "" when it has."""
    rid = _text(row, "readable_id")
    if _text(row, "step2_status") != STEP2_COMPLETE:
        return f"{rid} reads step 2 {_text(row, 'step2_status') or 'blank'}, not complete"
    if not cw.split_location(row.get("output_location"))[0]:
        return f"{rid} has no Shelf output location yet"
    if not _text(row, "output_location_verified"):
        return f"{rid} carries no verified stamp for its Shelf output"
    if not cw.split_location(row.get("processing_location"))[0]:
        return f"{rid} still points its processing location at {_text(row, 'processing_location') or 'nothing'}"
    return ""


def _blank_plan(item: Mapping, rows) -> dict:
    """The plan skeleton for one found folder."""
    return {"path": item["path"], "name": item["name"], "kind": item["kind"],
            "readable_ids": [_text(r, "readable_id") for r in rows], "shelf_path": None, "status": "",
            "mismatches": [], "files": 0, "bytes": 0, "deletable": False, "detail": ""}


def _plan_working_copy(plan: dict, rows) -> dict:
    """Finish the plan of a working copy: disposable once every row it served deposited and verified."""
    served = [r for r in rows if _text(r, "step2_status")]
    plan["readable_ids"] = [_text(r, "readable_id") for r in served] or plan["readable_ids"]
    gaps = [deposit_gap(r) for r in served]
    gaps = [g for g in gaps if g] or ([] if served else ["no row of this transect carries a Voyager 2 record"])
    if gaps:
        plan.update(status=STATUS_NOT_DEPOSITED, detail=f"{gaps[0]}; keep this working copy.")
        return plan
    plan["shelf_path"] = shelf_output_for(served)
    plan.update(status=STATUS_DEPOSITED, deletable=True,
                detail="Voyager 2 deposited and verified this transect's products on the Shelf; this working copy can go.")
    return plan


def _plan_output(plan: dict, rows, local_snapshot_fn: Callable, remote_snapshot_fn: Callable) -> dict:
    """Finish the plan of an output folder: deletable only when it matches its Shelf copy."""
    shelf_path = shelf_output_for([r for r in rows if _text(r, "output_location")])
    plan["shelf_path"] = shelf_path
    if shelf_path is None:
        plan.update(status=cw.STATUS_NOT_SHELVED,
                    detail="The registry does not place this output folder on the Shelf, so there is no copy to compare.")
        return plan
    try:
        result = cw.compare_snapshots(local_snapshot_fn(plan["path"]), remote_snapshot_fn(shelf_path))
    except Exception as exc:  # noqa: BLE001  (an ssh or disk failure is a line in the table, not a crash)
        plan.update(status=cw.STATUS_ERROR, detail=f"Could not compare the two copies: {exc}")
        return plan
    plan.update(mismatches=result["mismatches"], files=result["files"], bytes=result["bytes"],
                status=cw.STATUS_IDENTICAL if result["identical"] else cw.STATUS_DIFFERS,
                deletable=result["identical"])
    plan["detail"] = ("The Shelf copy matches file for file; the stage copy can go." if result["identical"]
                      else f"{len(result['mismatches'])} difference(s); keep the stage copy.")
    return plan


def _live_paths(item: Mapping) -> list[str]:
    """The folders whose lock says a run is using this item: the item, and for an output folder its working copy."""
    paths = [item["path"]]
    if item["kind"] == KIND_OUTPUT:
        paths.append(os.path.join(os.path.dirname(item["path"]), item["name"][:-len("_3doutput")] + PROCESSING_SUFFIX))
    return paths


def plan_item(item: Mapping, rows, facts_fn: Callable, local_snapshot_fn: Callable, remote_snapshot_fn: Callable,
              is_live_fn: Callable) -> dict:
    """What the tool knows about one found stage folder and whether it may be deleted.

    Parameters:
        item: a find_stage_folders entry.
        rows: every registry row.
        facts_fn(readable_id) -> {section: {key: {"value": ...}}}.
        local_snapshot_fn, remote_snapshot_fn, is_live_fn: as in clean_workbench.plan_folder.

    Returns:
        {"path", "name", "kind", "readable_ids", "shelf_path", "status",
         "mismatches", "files", "bytes", "deletable", "detail"}.
    """
    matched = (cw.rows_for_folder(item["path"], rows) if item["kind"] == KIND_WORKING_COPY
               else rows_for_output(item["name"], rows))
    plan = _blank_plan(item, matched)
    if item.get("test"):
        plan.update(status=STATUS_TEST_COPY,
                    detail="A Voyager 2 test run made this copy; its own clean step removes it after its deposit verifies.")
        return plan
    if not matched:
        plan.update(status=cw.STATUS_NO_ROW, detail="No registry row names this folder; look at it by hand first.")
        return plan
    owner = _reservation(matched, facts_fn)
    if owner:
        plan.update(status=STATUS_RESERVED,
                    detail=f"Voyager 2 turn {owner} holds this transect; finish or release it from the driver page first.")
        return plan
    if any(is_live_fn({"processing_location": path}) for path in _live_paths(item)):
        plan.update(status=cw.STATUS_LIVE, detail="A process holds this transect's lock; wait for it to finish.")
        return plan
    if item["kind"] == KIND_WORKING_COPY:
        return _plan_working_copy(plan, matched)
    return _plan_output(plan, matched, local_snapshot_fn, remote_snapshot_fn)


def plan(stage_root, rows, facts_fn: Callable, local_snapshot_fn: Callable, remote_snapshot_fn: Callable,
         is_live_fn: Callable, find_fn: Callable = find_stage_folders) -> dict:
    """The Voyager 2 stage table: one plan per working copy and output folder.

    Returns:
        {"root": the stage root, "folders": [plan_item dicts], "problems": [sentences]}.
    """
    root = _require_stage(stage_root)
    found = find_fn(root)
    plans = [plan_item(item, rows, facts_fn, local_snapshot_fn, remote_snapshot_fn, is_live_fn)
             for item in found["folders"]]
    return {"root": root, "folders": plans, "problems": found["problems"]}


def anchored(path, stage_root) -> tuple[str, str]:
    """(real path, kind) of a working copy or output folder strictly inside the stage and outside every test folder.

    Raises:
        TypeError: when path is not a string.
        ValueError: when the path is relative, a symlink, the stage itself or
            outside it, inside a test run folder, not a directory, or not named
            like a working copy or an output folder (each names the reason).
    """
    if not isinstance(path, str):
        raise TypeError(f"path must be a string, got {type(path).__name__}")
    if not path.strip() or not os.path.isabs(path):
        raise ValueError(f"the folder to delete must be an absolute path, got {path!r}")
    if os.path.islink(path.rstrip("/")):
        raise ValueError(f"{path} is a symlink; only a real folder on the Voyager 2 stage can be deleted")
    real, root = os.path.realpath(path), os.path.realpath(_require_stage(stage_root))
    if real == root or not real.startswith(root.rstrip("/") + "/"):
        raise ValueError(f"{path} is not inside the Voyager 2 stage {root}")
    if _is_test_path(real, root):
        raise ValueError(f"{path} belongs to a Voyager 2 test run, whose own clean step removes it")
    kind = _kind_of(os.path.basename(real))
    if kind is None:
        raise ValueError(f"{path} is neither a working copy ({{SITE}}_{{T#}}_3D) nor an output folder "
                         f"({{SITE}}_{{T#}}_3doutput)")
    if not os.path.isdir(real):
        raise ValueError(f"{path} is not a directory")
    return real, kind


def delete_folder(path, stage_root, is_live_fn: Callable, rmtree_fn: Callable = shutil.rmtree) -> dict:
    """Remove one working copy or output folder from the Voyager 2 stage, anchored and not live.

    Returns:
        {"deleted": real path, "bytes": size counted before the delete, "kind"}.

    Raises:
        ValueError: from anchored(), or when a process holds the transect's lock.
        OSError: when the removal fails (names the folder).
    """
    real, kind = anchored(path, stage_root)
    item = {"path": real, "name": os.path.basename(real), "kind": kind}
    if any(is_live_fn({"processing_location": p}) for p in _live_paths(item)):
        raise ValueError(f"{real} is in use by a run that is processing right now; deleting is blocked until it stops.")
    size = cw.folder_bytes(real)
    try:
        rmtree_fn(real)
    except OSError as exc:
        raise OSError(f"could not delete {real}: {exc}") from exc
    return {"deleted": real, "bytes": size, "kind": kind}


def processing_log_row(path: str, shelf_path: str | None, readable_ids, initials: str, size_bytes: int, kind: str,
                       now: Callable[[], str] | None = None) -> dict:
    """The processing_log row for one Voyager 2 stage deletion, shaped over clean_workbench.PROCESSING_LOG_COLUMNS."""
    stamp = now() if now else datetime.now(cw.AST).isoformat(timespec="seconds")
    ids = ", ".join(str(r) for r in readable_ids) or "no registry row"
    why = ("after the Voyager 2 deposit of its products verified" if kind == KIND_WORKING_COPY
           else "after a name-and-size match with the Shelf copy")
    return {
        "timestamp": stamp, "module": cw.LOG_MODULE, "origin": cw.LOG_ORIGIN,
        "purpose": f"clean {PLACE_WORDS} by {initials}: {ids}", "status": cw.LOG_STATUS, "duration_s": "",
        "source_uri": path, "destination_uri": shelf_path or "",
        "notes": f"{kind} removed from the {PLACE_WORDS} {why} ({size_bytes} bytes)",
    }


def _test_run_shelf(stamp: str, rows, facts_fn: Callable) -> str | None:
    """The voyager2_test output_shelf value naming this test run's own stamp, or None.

    Every row a test run touched carries the same voyager2_test facts
    (clean_voyager2_stage's own test fixtures and the real 2026-09-27 test
    run both do), so the first row whose output_shelf ends in
    "_test_<stamp>" answers for all of them.
    """
    suffix = f"_test_{stamp}"
    for row in rows:
        rid = _text(row, "readable_id")
        if not rid:
            continue
        facts = facts_fn(rid) or {}
        value = ((facts.get(TEST_RUN_FACT_SECTION) or {}).get(TEST_RUN_SHELF_KEY) or {}).get("value")
        if isinstance(value, str) and value.endswith(suffix):
            return value
    return None


def _orphan_detail(name: str, path: str, is_dir: bool, rows, facts_fn: Callable, shelf_kind_fn: Callable) -> tuple[str, str]:
    """(kind, detail sentence) for one top-level stage item that is not an owned batch folder."""
    test_match = TEST_FOLDER_NAME.match(name)
    if test_match:
        shelf = _test_run_shelf(name[len("test_"):], rows, facts_fn)
        if shelf is None:
            return ORPHAN_TEST_RUN, ("A Voyager 2 test run's own folder; no registry row still names its Shelf "
                                     "copy, so VICARIUS cannot say whether one exists. Confirm by hand before removing it.")
        try:
            kind = shelf_kind_fn(cw.split_location(shelf)[1])
        except Exception as exc:  # noqa: BLE001  (an ssh or disk failure is a line in the table, not a crash)
            return ORPHAN_TEST_RUN, f"A Voyager 2 test run's own folder; its Shelf copy at {shelf} could not be read ({exc})."
        if kind in SHELF_PRESENT_KINDS:
            return ORPHAN_TEST_RUN, (f"A Voyager 2 test run's own folder; its Shelf copy is still at {shelf}, so "
                                     "this local copy is a safe duplicate.")
        return ORPHAN_TEST_RUN, f"A Voyager 2 test run's own folder; its Shelf copy at {shelf} is gone."
    if BATCH_FOLDER_NAME.match(name):
        return (ORPHAN_BATCH, f"No batch record names {name} (its runs/{name}/batch.json is gone); look at "
                              f"{'this folder' if is_dir else 'this file'} by hand before removing it.")
    return (ORPHAN_LOOSE, f"Not a batch folder, a test run, a working copy or an output folder; look at "
                         f"{'this folder' if is_dir else 'this file'} by hand before removing it.")


def orphan_entries(stage_root, known_batch_ids, rows, facts_fn: Callable, shelf_kind_fn: Callable,
                   listdir: Callable = os.listdir, isdir: Callable = os.path.isdir,
                   islink: Callable = os.path.islink) -> dict:
    """Every top-level Voyager 2 stage item no current batch record owns (T20261104-165238).

    A batch_v2_<stamp> folder counts as owned, and is left out here, when its
    id is in known_batch_ids (every batch_v2_* folder under runs/ that still
    carries a batch.json: its own done turns' kept copies are listed by
    plan(), not here). Every other top-level entry -- an orphaned batch
    folder whose record is gone, a Voyager 2 test run's own folder, or a
    loose file or folder of any other name -- is listed whole, never walked
    into: VICARIUS does not try to classify what is inside an item nothing
    owns.

    Parameters:
        stage_root: the Voyager 2 stage root.
        known_batch_ids: the batch_v2_<stamp> ids a real batch.json backs.
        rows, facts_fn: the registry's rows and registry.fact_sections, read
            for a test run's own Shelf copy only.
        shelf_kind_fn: path -> remote.path_kind's own words ("dir", "file",
            "absent", ...), read only for a test run's own Shelf copy.
    Returns:
        {"root", "entries": [{"path", "name", "kind", "is_dir", "bytes",
         "detail"}], "problems": [sentences]}, entries sorted by path.
    """
    root = _require_stage(stage_root)
    if not isdir(root):
        return {"root": root, "entries": [], "problems": [f"The Voyager 2 stage {root} does not exist or is not a directory."]}
    try:
        names = sorted(listdir(root))
    except OSError as exc:
        return {"root": root, "entries": [], "problems": [f"Could not list {root}: {exc}."]}
    entries, problems = [], []
    for name in names:
        if name.startswith("."):
            continue
        path = os.path.join(root, name)
        is_dir = isdir(path) and not islink(path)
        if BATCH_FOLDER_NAME.match(name) and name in known_batch_ids:
            continue
        size = cw.folder_bytes(path) if is_dir else _file_bytes(path, problems)
        kind, detail = _orphan_detail(name, path, is_dir, rows, facts_fn, shelf_kind_fn)
        entries.append({"path": path, "name": name, "kind": kind, "is_dir": is_dir, "bytes": size, "detail": detail})
    entries.sort(key=lambda e: e["path"])
    return {"root": root, "entries": entries, "problems": problems}


def _file_bytes(path: str, problems: list) -> int:
    """A loose file's size; 0 and a noted problem when it cannot be read."""
    try:
        return os.path.getsize(path)
    except OSError as exc:
        problems.append(f"Could not measure {path}: {exc}.")
        return 0


def remove_orphan(path, stage_root, known_batch_ids, is_live_fn: Callable, rmtree_fn: Callable = shutil.rmtree,
                  remove_fn: Callable = os.remove) -> dict:
    """Remove one top-level orphan item (a folder or a loose file) from the Voyager 2 stage.

    Anchored one level below the stage root only (orphan_entries never lists
    anything deeper), never a batch_v2_<stamp> folder a real batch.json still
    backs (known_batch_ids, read fresh by the caller; this function trusts
    no earlier listing), and never live.

    Returns:
        {"deleted": real path, "bytes": size counted before the removal, "is_dir"}.
    Raises:
        TypeError: when path is not a string.
        ValueError: when the path is relative, a symlink, the stage itself, outside it, not a
            direct top-level child of the stage, a batch folder a real record still owns, or when
            a process holds its lock.
        OSError: when the removal fails (names the item).
    """
    if not isinstance(path, str):
        raise TypeError(f"path must be a string, got {type(path).__name__}")
    if not path.strip() or not os.path.isabs(path):
        raise ValueError(f"the item to remove must be an absolute path, got {path!r}")
    if os.path.islink(path.rstrip("/")):
        raise ValueError(f"{path} is a symlink; only a real top-level item on the Voyager 2 stage can be removed")
    real, root = os.path.realpath(path), os.path.realpath(_require_stage(stage_root))
    if real == root or not real.startswith(root.rstrip("/") + "/"):
        raise ValueError(f"{path} is not inside the Voyager 2 stage {root}")
    if os.path.dirname(real) != root:
        raise ValueError(f"{path} is not a direct top-level item of the Voyager 2 stage {root}")
    name = os.path.basename(real)
    if BATCH_FOLDER_NAME.match(name) and name in known_batch_ids:
        raise ValueError(f"{real} is a Voyager 2 batch a real record still owns (runs/{name}/batch.json exists); "
                         "its own done turns are removed one at a time, through Remove working copy")
    if is_live_fn({"processing_location": real}):
        raise ValueError(f"{real} is in use by a run that is processing right now; removing is blocked until it stops.")
    is_dir = os.path.isdir(real)
    size = cw.folder_bytes(real) if is_dir else os.path.getsize(real)
    try:
        rmtree_fn(real) if is_dir else remove_fn(real)
    except OSError as exc:
        raise OSError(f"could not remove {real}: {exc}") from exc
    return {"deleted": real, "bytes": size, "is_dir": is_dir}


def orphan_log_row(path: str, is_dir: bool, kind: str, initials: str, size_bytes: int,
                   now: Callable[[], str] | None = None) -> dict:
    """The processing_log row for one orphan removal, shaped over clean_workbench.PROCESSING_LOG_COLUMNS."""
    stamp = now() if now else datetime.now(cw.AST).isoformat(timespec="seconds")
    return {
        "timestamp": stamp, "module": cw.LOG_MODULE, "origin": cw.LOG_ORIGIN,
        "purpose": f"clean {PLACE_WORDS} by {initials}: {kind}", "status": cw.LOG_STATUS, "duration_s": "",
        "source_uri": path, "destination_uri": "",
        "notes": f"{kind} ({'folder' if is_dir else 'file'}) removed from the {PLACE_WORDS}, no batch record "
                 f"owning it ({size_bytes} bytes)",
    }


__all__ = [
    "OUTPUT_FOLDER_NAME", "TEST_FOLDER_NAME", "MAX_WALK_DEPTH", "KIND_WORKING_COPY", "KIND_OUTPUT",
    "STATUS_TEST_COPY", "STATUS_RESERVED", "STATUS_NOT_DEPOSITED", "STATUS_DEPOSITED", "find_stage_folders",
    "rows_for_output", "shelf_output_for", "deposit_gap", "plan_item", "plan", "anchored", "delete_folder",
    "processing_log_row", "BATCH_FOLDER_NAME", "ORPHAN_BATCH", "ORPHAN_TEST_RUN", "ORPHAN_LOOSE",
    "orphan_entries", "remove_orphan", "orphan_log_row",
]
