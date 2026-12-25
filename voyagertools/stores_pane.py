#!/usr/bin/env python3
"""
Module: voyagertools/stores_pane.py
Purpose: The Stores pane of the Atlas control panel: the store settings of the
         3D program (which shared folder on the storage server holds working
         copies, finished seasons and products), the driver's card for each
         place, the finished list in fill order with the place now receiving
         closings marked, Add place, the status of a place, and the switch
         that decides whether new batches use the new places (layout 2) or
         the old places (layout 1). Admin mode only.
Inputs:  the store settings file places3d.json, read and written only through
         the path library layout3d (load_settings, save_settings,
         store_places, store_estimate_gb, Place); the driver's store readings
         (GET /api/stores) and write test (POST /api/stores/write-test)
         through driver_client; the driver's login for finding a shared
         folder's volume and testing a place before it is saved.
Outputs: JSON answers; a save of places3d.json through layout3d.save_settings
         signed with the typed initials. Nothing else is written.

Routes (under /voyager-tools):
    GET  /api/stores                      settings, cards, finished list
    POST /api/stores/place                {share, reserve_gb, role, initials, confirm}
    POST /api/stores/place/status         {place, status, initials, confirm}
    POST /api/stores/switch               {layout_version, initials, confirm}

The pane is found by views.discover_panes through its file name
(*_pane.py) and its register(blueprint) function.

Example:
    info = register(voyager_tools_bp)   # {"key": "stores", "title": "Stores", ...}
"""
from __future__ import annotations

import dataclasses
import hashlib
import importlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import jsonify

# --- constants ---------------------------------------------------------------

PANE = {
    "key": "stores", "title": "Stores", "template": "voyager_tools/panes_stores.html", "admin": True,
    "script": "vt_stores.js",
    "tip": ("Show the shared folders that hold working copies, finished seasons and products, their room, "
            "add a place, and switch new batches to the new places. VICARIUS takes the server folders of every "
            "batch on the new places from these stores, never from the Shelf folder of Driver settings."),
}
URL_STATE = "/api/stores"
URL_PLACE = "/api/stores/place"
URL_STATUS = "/api/stores/place/status"
URL_SWITCH = "/api/stores/switch"
SERVER_ROLES = ("working", "finished", "products")
ROLE_WORKING, ROLE_FINISHED = "working", "finished"
LAYOUT_VERSIONS = (1, 2)
LAYOUT_NEW = 2
SETTABLE_STATUSES = ("active", "read_only")
STATUS_ACTIVE = "active"
PLACES_SECTION = "places"
LOCAL_SECTION = "local"   # layout3d.LOCAL_SECTION: the folders on this machine
SERVER_KIND = "server"
WRITE_TEST_PASSED = "passed"
# A share as DSM names it and the path library accepts it (layout3d _SHARE): a letter or digit first, then
# letters, digits, underscore, dot or hyphen, 63 characters at most. ".." and "/" can never match.
SHARE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,62}\Z")
VOLUME_ROOT = re.compile(r"^/volume[0-9]+/(?P<share>[^/]+)\Z")
# A place name as the path library (layout3d _NAME) and the driver accept it: lower-case letters, digits and
# underscore, a letter first, 63 characters at most. A place added here is named for its share in lower case.
PLACE_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,62}\Z")
MAX_RESERVE_GB = 1_000_000          # a petabyte: no shared folder here comes near it
GB = 1_000_000_000                  # the driver's unit (driver/space.py GB)
HEADROOM = 1.25                     # the driver's headroom factor (nas.yaml headroom_factor), as choose_place uses
RACE_WINDOW_S = 60                  # a record made this recently without layout_version holds the switch
MINUTE_STAMP_ROUNDING_S = 60        # a stamp without seconds is up to a minute earlier than the record it names
RECORD_TIME_KEYS = ("created_at", "made_at", "started_at")
DRIVER_STAMP_FORMAT = "%Y-%m-%d %H:%M AST"   # the driver's created_at (driver/state.py ast_now)
DRIVER_STAMP_SECONDS_FORMAT = "%Y-%m-%d %H:%M:%S AST"
SSH_UNREACHABLE_CODES = (124, 255)  # driver.remote.SSH: 124 a timeout, 255 ssh's own failure
FIND_TIMEOUT_S = 60
LAYOUT_MODULE = "layout3d"
HTTP_BAD_REQUEST, HTTP_NOT_FOUND, HTTP_CONFLICT = 400, 404, 409
HTTP_SERVER_ERROR, HTTP_BAD_GATEWAY = 500, 502
AST = timezone(timedelta(hours=-4))
LINE_NOT_SAVED = "nothing was saved"


class StoresError(Exception):
    """A refusal of this pane; carries one sentence and the HTTP status it travels with."""

    def __init__(self, message: str, status: int = HTTP_BAD_REQUEST):
        super().__init__(message)
        self.status = status


# --- seams -------------------------------------------------------------------

def _host():
    """The views module this pane registers on (imported late: views imports this file at its end)."""
    from . import views
    return views


def _layout_default():
    """The path library layout3d, imported from the registry folder the panel already reads (views.REGISTRY_LIB_DIR)."""
    path = str(_host().REGISTRY_LIB_DIR)
    if path not in sys.path:
        sys.path.insert(0, path)
    return importlib.import_module(LAYOUT_MODULE)


def _driver_ssh():
    """An SSH session over the driver's own login, built from its nas.yaml as the Workbench scan does."""
    host = _host()
    remote = host._driver_module("remote")
    cfg = host.deps.nas_config()
    if not cfg.get("host") or not cfg.get("user") or not cfg.get("key"):
        raise StoresError("The driver's nas.yaml names no storage server login, so no shared folder can be "
                          "looked up; " + LINE_NOT_SAVED + ".", HTTP_SERVER_ERROR)
    return remote, remote.SSH(cfg.get("host"), cfg.get("user"), cfg.get("key"))


def _find_share_roots_default(share: str) -> list[str]:
    """Every /volume<N>/<share> folder on the storage server, read over the driver's login.

    Parameters:
        share: a share name that already matched SHARE_PATTERN (no space, slash or quote can reach the shell).
    Returns:
        The absolute folders found, sorted; [] when no volume holds one.
    Raises:
        StoresError: 502 when the server could not be reached or refused the command.
    """
    remote, ssh = _driver_ssh()
    script = 'for d in /volume[0-9]*/"$1"; do [ -d "$d" ] && printf "%s\\n" "$d"; done; exit 0'
    rc, out, err = ssh.run(["sh", "-c", script, "sh", share], timeout=FIND_TIMEOUT_S)
    if rc != 0:
        detail = " ".join(str(err).split())[:200] or f"exit code {rc}"
        why = "could not be reached" if rc in SSH_UNREACHABLE_CODES else "refused the volume search"
        raise StoresError(f"The storage server {why} ({detail}); {LINE_NOT_SAVED}.", HTTP_BAD_GATEWAY)
    return sorted(line.strip() for line in out.splitlines() if line.strip())


def _candidate_write_test_default(place) -> object:
    """The driver's write test (driver/stores.py write_test) on a place not saved yet, over the driver's login.

    Raises:
        StoresError: 409 when the driver's store readings are not installed on this machine.
    """
    host = _host()
    try:
        stores = host._driver_module("stores")
    except ImportError as exc:
        raise StoresError("The driver's write test (driver/stores.py) is not installed on this machine yet, so "
                          f"no place can be tested; {LINE_NOT_SAVED}.", HTTP_CONFLICT) from exc
    _remote, ssh = _driver_ssh()
    return stores.write_test(place, ssh)


def _open_records_default() -> list[dict]:
    """Every open batch of the two Voyager lanes and every unfinished manual edit job, as {kind, id, created_at, layout_version?}.

    Raises:
        StoresError: the driver could not be read (the switch waits rather than guess).
    """
    host = _host()
    records = []
    for lane in ("voyager1", "voyager2"):
        status = _driver(host, "status", lane=lane)
        batch = status.get("batch") if isinstance(status, Mapping) else None
        if isinstance(batch, Mapping):
            records.append(dict(batch, kind=f"{lane} batch", id=str(batch.get("batch_id") or "")))
    try:
        jobs = host.deps.active_jobs()
    except Exception as exc:  # noqa: BLE001  (every job store error means: the jobs cannot be read now)
        raise StoresError(f"The manual edit jobs cannot be read, so the switch waits: {exc}", HTTP_SERVER_ERROR)
    for job in jobs:
        if isinstance(job, Mapping):
            records.append(dict(job, kind="manual edit job", id=str(job.get("job_id") or "")))
    return records


class StoresDeps:
    """The pane's seams; a test replaces attributes with stand-ins.

    Attributes: layout() -> the layout3d module; find_share_roots(share) -> [absolute folders];
    candidate_write_test(place) -> a reading with write_test "passed" or "failed";
    open_records() -> [record dicts]; now_iso() -> the time now, ISO with its offset.
    """

    def __init__(self):
        """Wire the production defaults."""
        self.layout: Callable = _layout_default
        self.find_share_roots: Callable[[str], list] = _find_share_roots_default
        self.candidate_write_test: Callable = _candidate_write_test_default
        self.open_records: Callable[[], list] = _open_records_default
        self.now_iso: Callable[[], str] = lambda: datetime.now(AST).isoformat(timespec="seconds")


deps = StoresDeps()


# --- reading and writing the settings ------------------------------------------

def _load(layout):
    """The settings through layout3d.load_settings; its refusal becomes one sentence (409)."""
    try:
        return layout.load_settings()
    except layout.LayoutError as exc:
        raise StoresError(f"{exc} Nothing can be changed until the file reads.", HTTP_CONFLICT) from exc


def _document(settings) -> dict:
    """The settings file as JSON, read from the file `settings` came from and checked to be those same bytes."""
    source = getattr(settings, "source_path", None)
    if not source:
        raise StoresError("The store settings carry no file path, so they cannot be changed here.", HTTP_SERVER_ERROR)
    try:
        raw = Path(source).read_bytes()
    except OSError as exc:
        raise StoresError(f"The store settings file {source} could not be read: {exc.strerror}.",
                          HTTP_SERVER_ERROR) from exc
    expected = getattr(settings, "source_sha256", None)
    if expected and hashlib.sha256(raw).hexdigest() != expected:
        raise StoresError(f"The store settings file {source} changed while it was read; reload the pane and "
                          "repeat the change.", HTTP_CONFLICT)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise StoresError(f"The store settings file {source} is not JSON.", HTTP_CONFLICT) from exc
    if not isinstance(data, dict):
        raise StoresError(f"The store settings file {source} does not hold one JSON object.", HTTP_CONFLICT)
    return data


def _save(layout, settings, document: dict, initials: str) -> None:
    """Validate the changed document through the library, then save it with layout3d.save_settings.

    The document is read back by layout3d.load_settings from a throwaway copy
    (a temporary folder, removed at once), so every rule of the library
    checks it before the real file is touched; the save itself refuses a file
    that changed since `settings` was read.

    Raises:
        StoresError: 409 for a refusal of the library (its sentence), 500 when the library's settings cannot be rebuilt.
    """
    source = settings.source_path
    with tempfile.TemporaryDirectory(prefix="vt_stores_") as folder:
        candidate = os.path.join(folder, os.path.basename(source))
        with open(candidate, "w", encoding="utf-8") as fh:
            json.dump(document, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        try:
            parsed = layout.load_settings(candidate)
        except layout.LayoutError as exc:
            raise StoresError(f"{_plain(exc, candidate, source)} {LINE_NOT_SAVED.capitalize()}.", HTTP_CONFLICT)
    try:
        changed = dataclasses.replace(parsed, source_path=source,
                                      source_sha256=getattr(settings, "source_sha256", None))
    except TypeError as exc:
        raise StoresError(f"The path library's settings cannot be rebuilt ({exc}); {LINE_NOT_SAVED}.",
                          HTTP_SERVER_ERROR) from exc
    try:
        layout.save_settings(changed, initials, source)
    except layout.LayoutError as exc:
        raise StoresError(f"{exc} {LINE_NOT_SAVED.capitalize()}.", HTTP_CONFLICT) from exc


def _plain(exc: Exception, candidate: str, source: str) -> str:
    """The library's sentence about the throwaway copy, naming the real file instead."""
    return str(exc).replace(candidate, source).strip()


def local_places(settings) -> list[dict]:
    """The local places of the settings (the folders on this machine a batch on the new places works in), in file order.

    Example: [{"name": "tear_processing", "root": "/mnt/tear/3d/processing", "status": "active",
    "reserve_gb": 200}, {"name": "tear_analysis", ...}].
    """
    return [{"name": p.name, "root": p.root, "status": p.status, "reserve_gb": p.reserve_gb}
            for p in settings.places if getattr(p, "group", None) == LOCAL_SECTION]


def _server_places(settings) -> list:
    """The server places of the places section, in file order (local, raw video and old places are not offered)."""
    return [p for p in settings.places
            if getattr(p, "group", PLACES_SECTION) == PLACES_SECTION and p.kind == SERVER_KIND]


# --- the driver ----------------------------------------------------------------

def _driver(host, method: str, *args, lane: str | None = None):
    """A driver client call through views._driver_call; its RequestError becomes a StoresError."""
    try:
        if lane is None:
            return host._driver_call(method, *args)
        return host._driver_call(method, *args, lane=lane)
    except host.RequestError as exc:
        raise StoresError(str(exc), exc.status) from exc


def _readings_by_place(cards: Mapping) -> dict:
    """The driver's readings keyed by place name."""
    out = {}
    for item in cards.get("readings") or []:
        if isinstance(item, Mapping) and isinstance(item.get("place"), str):
            out[item["place"]] = item
    return out


def _value(item, key: str):
    """A key of a reading, whether it came as a dict (the route) or a StoreReading (the library)."""
    if isinstance(item, Mapping):
        return item.get(key)
    return getattr(item, key, None)


# --- the finished list ------------------------------------------------------------

def finished_list(layout, settings, readings: Mapping) -> tuple[list[dict], str]:
    """The finished places in fill order, the one now receiving closings marked, and one line saying why.

    The rule is the library's choose_place for the finished store: list order;
    a read only place is passed over; the first place whose free room less one
    transect's estimate times the headroom stays above its reserve receives;
    an unreadable place, or one whose last write test failed, pauses the
    closing there and is never skipped for the next.

    Returns:
        ([{name, share, root, status, position, receiving}], line).
    """
    places = list(layout.store_places(settings, ROLE_FINISHED))
    need = layout.store_estimate_gb(settings, ROLE_FINISHED) * GB * HEADROOM
    rows, receiver, line = [], None, ""
    for position, place in enumerate(places, start=1):
        rows.append({"name": place.name, "share": place.share, "root": place.root, "status": place.status,
                     "position": position, "receiving": False})
    for row, place in zip(rows, places):
        if place.status != STATUS_ACTIVE:
            continue
        reading = readings.get(place.name)
        free = _value(reading, "free_bytes") if reading is not None else None
        if reading is None or _value(reading, "error") or not isinstance(free, int):
            line = f"Closings wait: {place.share} could not be read."
            break
        if _value(reading, "write_test") == "failed":
            line = f"Closings wait: the last write test on {place.share} failed."
            break
        if free - need >= place.reserve_gb * GB:
            row["receiving"], receiver = True, place
            line = f"Closings go to {place.share}."
            break
    if receiver is None and not line:
        line = ("Closings wait: no finished place has room." if places
                else "Closings wait: the finished list is empty.")
    return rows, line


def _state(host) -> dict:
    """The pane's model: the settings, the driver's cards and the finished list."""
    layout = deps.layout()
    out = {"settings_error": None, "cards": [], "reports": [], "cards_error": None, "finished": [],
           "finished_line": "", "places": [], "local": [], "stores": {}, "settings": {}, "read_at": deps.now_iso()}
    try:
        cards = _driver(host, "stores")
    except StoresError as exc:
        cards = {}
        out["cards_error"] = str(exc)
    out["cards"] = list(cards.get("readings") or [])
    out["reports"] = list(cards.get("reports") or [])
    if cards.get("settings_error"):
        out["cards_error"] = str(cards["settings_error"])
    try:
        settings = _load(layout)
    except StoresError as exc:
        out["settings_error"] = str(exc)
        return out
    document = _document(settings)
    out["settings"] = {"program": settings.program,
                       "layout_version_for_new_batches": settings.layout_version_for_new_batches,
                       "saved_at": document.get("saved_at", ""), "saved_by": document.get("saved_by", "")}
    out["places"] = [{"name": p.name, "share": p.share, "root": p.root, "status": p.status,
                      "reserve_gb": p.reserve_gb, "roles": list(getattr(p, "roles", ()))}
                     for p in _server_places(settings)]
    out["local"] = local_places(settings)
    out["stores"] = {role: [p.name for p in layout.store_places(settings, role)] for role in SERVER_ROLES}
    out["estimates_gb"] = {role: layout.store_estimate_gb(settings, role) for role in SERVER_ROLES}
    out["finished"], out["finished_line"] = finished_list(layout, settings, _readings_by_place(cards))
    return out


# --- validation ------------------------------------------------------------------

def _share(value) -> str:
    """A share name typed as DSM shows it; refuses blank, a slash, "..", a space, a control character or a long name."""
    if not isinstance(value, str) or not value.strip():
        raise StoresError("Type the shared folder's name first.")
    text = value.strip()
    if not SHARE_PATTERN.fullmatch(text) or ".." in text:
        raise StoresError("A shared folder's name is letters, digits, underscore, dot or hyphen, 63 characters at "
                          "most, starting with a letter or digit; " + LINE_NOT_SAVED + ".")
    return text


def _place_name(share: str) -> str:
    """The place name of a share, its name in lower case, refused unless it meets the library's place name rule.

    Example:
        _place_name("ArchiveB_TEST")   # "archiveb_test"; "Archive-11" is refused (a hyphen)
    """
    name = share.lower()
    if not PLACE_NAME_PATTERN.fullmatch(name):
        raise StoresError(f"The place name made from {share} would be {name}, and a place name is lower-case "
                          "letters, digits and underscore starting with a letter, so this shared folder cannot be "
                          f"added here; {LINE_NOT_SAVED}.")
    return name


def _reserve_gb(value) -> int:
    """A whole number of GB from 0 to MAX_RESERVE_GB; a bool or text is refused."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_RESERVE_GB:
        raise StoresError(f"The reserve must be a whole number of GB from 0 to {MAX_RESERVE_GB:,}.")
    return value


def _role(value) -> str:
    """One of the three server roles."""
    if value not in SERVER_ROLES:
        raise StoresError("The role must be working, finished or products.")
    return value


def _layout_version(value) -> int:
    """1 or 2 as a whole number; a bool, text or a float is refused."""
    if isinstance(value, bool) or not isinstance(value, int) or value not in LAYOUT_VERSIONS:
        raise StoresError("The layout version must be 1 (the old places) or 2 (the new places).")
    return value


def _parse_stamp(text: str):
    """One time stamp as (an aware datetime, the rounding it carries in seconds), or None when it does not read.

    Reads ISO with or without its offset (a manual edit job's created_at; no
    offset means AST) and the driver's 'YYYY-MM-DD HH:MM AST' (a batch's
    created_at, seconds cut off, so up to MINUTE_STAMP_ROUNDING_S early), with
    seconds too.

    Example:
        _parse_stamp("2026-12-25 02:00 AST")  # (2026-12-25 02:00-04:00, 60)
    """
    text = text.strip()
    try:
        stamp = datetime.fromisoformat(text)
        return (stamp if stamp.tzinfo else stamp.replace(tzinfo=AST)), 0
    except ValueError:
        pass
    for form, rounding in ((DRIVER_STAMP_FORMAT, MINUTE_STAMP_ROUNDING_S), (DRIVER_STAMP_SECONDS_FORMAT, 0)):
        try:
            return datetime.strptime(text, form).replace(tzinfo=AST), rounding
        except ValueError:
            continue
    return None


def _record_time(record: Mapping):
    """The time a record was made and its rounding in seconds, from its first readable time key, or None."""
    for key in RECORD_TIME_KEYS:
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            parsed = _parse_stamp(value)
            if parsed is not None:
                return parsed
    return None


def refuse_recent_unversioned(records: Sequence[Mapping], now_iso: str) -> None:
    """Refuse the switch while a record made in the last minute lacks layout_version (a race with a Start).

    A record without layout_version holds the switch when it was made less
    than RACE_WINDOW_S ago (a stamp without seconds widens that by the
    minute's rounding), when its time lies ahead of now, or when it carries no
    time the pane can read: the guard fails closed.

    Raises:
        StoresError: 409 naming the record.
    """
    now = datetime.fromisoformat(now_iso)
    for record in records:
        if not isinstance(record, Mapping) or "layout_version" in record:
            continue
        what = f"{record.get('kind') or 'record'} {record.get('id') or ''}".strip()
        made = _record_time(record)
        if made is None:
            raise StoresError(f"The {what} has no layout version and no time of making that VICARIUS can read; "
                              "the switch waits until it carries one or closes.", HTTP_CONFLICT)
        stamp, rounding = made
        if now - stamp <= timedelta(seconds=RACE_WINDOW_S + rounding):
            raise StoresError(f"The {what} was made less than a minute ago without a layout version; wait a "
                              "minute and switch again.", HTTP_CONFLICT)


def _require_working_ready(host, layout, settings) -> None:
    """Refuse the switch to 2 while the working list is empty or its first active place lacks a passed write test."""
    working = [p for p in layout.store_places(settings, ROLE_WORKING) if p.status == STATUS_ACTIVE]
    if not working:
        raise StoresError("The working list names no active place, so new batches stay on the old places.",
                          HTTP_CONFLICT)
    place = working[0]
    cards = _driver(host, "stores")
    reading = _readings_by_place(cards).get(place.name)
    result = _value(reading, "write_test") if reading is not None else None
    if result != WRITE_TEST_PASSED:
        last = f"its last write test {result}" if result else "no write test on record"
        raise StoresError(f"The working place {place.share} has {last}, so new batches stay on the old places; "
                          "the driver runs the test when the place is read.", HTTP_CONFLICT)


# --- the routes -----------------------------------------------------------------

def api_state():
    """GET: the settings, the driver's cards, and the finished list in fill order with its receiver marked."""
    return jsonify(_state(_host()))


def add_place(share_value, reserve_value, role_value, initials: str, *, dry_run: bool = False) -> dict:
    """Find the share's volume, test it, then save it at the end of the role's list.

    The one path by which a place enters the store settings: the Add place
    route and the terminal command (voyagertools/stores_cli.py) both call it.

    Parameters:
        share_value: the shared folder's name as DSM shows it.
        reserve_value: the room in GB VICARIUS always leaves free on it.
        role_value: "working", "finished" or "products".
        initials: the validated, upper-cased initials the save is signed with.
        dry_run: True stops after the volume is found: nothing is tested on the server and nothing is saved.
    Returns:
        {"ok", "place", "share", "root", "role", "position", "line"}; a dry run answers "ok" False with the
        position the place would take.
    Raises:
        StoresError: a bad value (400), an unknown share (404), a share already a place, a refused or failed
        write test, or a refusal of the path library (409); a storage server that cannot be reached or has no
        login (500, 502); nothing is saved in any of these.
    """
    share, reserve, role = _share(share_value), _reserve_gb(reserve_value), _role(role_value)
    name = _place_name(share)
    layout = deps.layout()
    settings = _load(layout)
    for place in settings.places:
        if place.name == name or (place.share or "").lower() == name:
            raise StoresError(f"{share} is already a place of the store settings, as {place.name}; "
                              f"{LINE_NOT_SAVED}.", HTTP_CONFLICT)
    root = _one_root(share, deps.find_share_roots(share))
    if dry_run:
        position = len(layout.store_places(settings, role)) + 1
        return {"ok": False, "place": name, "share": share, "root": root, "role": role, "position": position,
                "line": f"{share} is {root} on the storage server; it would take position {position} of the "
                        f"{role} list with {reserve} GB always left free."}
    candidate = layout.Place(name=name, group=PLACES_SECTION, kind=SERVER_KIND, root=root, share=share,
                             program=settings.program, status=STATUS_ACTIVE, reserve_gb=reserve, vault_label=None,
                             roles=(role,))
    try:
        reading = deps.candidate_write_test(candidate)
    except ValueError as exc:
        why = " ".join(str(exc).split())[:200] or "it gave no reason"
        raise StoresError(f"The driver refused to test {root} ({why}); {LINE_NOT_SAVED}.", HTTP_CONFLICT) from exc
    if _value(reading, "write_test") != WRITE_TEST_PASSED:
        why = _value(reading, "error") or "the bytes read back differ or the file could not be written"
        raise StoresError(f"The write test on {root} failed ({why}); {LINE_NOT_SAVED}.", HTTP_CONFLICT)
    document = _document(settings)
    document.setdefault(PLACES_SECTION, []).append(
        {"name": name, "kind": SERVER_KIND, "share": share, "root": root, "reserve_gb": reserve,
         "status": STATUS_ACTIVE})
    listed = document.setdefault("stores", {}).setdefault(role, {}).setdefault("places", [])
    listed.append(name)
    _save(layout, settings, document, initials)
    return {"ok": True, "place": name, "share": share, "root": root, "role": role, "position": len(listed),
            "line": f"{share} was added at position {len(listed)} of the {role} list."}


def api_add_place():
    """POST {share, reserve_gb, role, initials, confirm}: find the share's volume, test it, then save it at the end of the role's list."""
    host = _host()
    body = host._json_body()
    host._confirmed(body)
    initials = host._initials(body)
    answer = add_place(body.get("share"), body.get("reserve_gb"), body.get("role"), initials)
    try:
        answer["reading"] = _driver(host, "write_test", answer["place"], initials)
    except StoresError as exc:
        answer["driver_line"] = f"The place is saved; the driver's own write test did not run: {exc}"
    return jsonify(answer)


def _one_root(share: str, roots: Sequence[str]) -> str:
    """The one /volume<N>/<share> folder found, or a refusal: none (404), several or a wrong shape (409)."""
    roots = [r for r in roots if isinstance(r, str)]
    if not roots:
        raise StoresError(f"No volume of the storage server holds a shared folder named {share}; check the name "
                          f"as DSM shows it. {LINE_NOT_SAVED.capitalize()}.", HTTP_NOT_FOUND)
    if len(roots) > 1:
        raise StoresError(f"{share} was found on {len(roots)} volumes ({', '.join(roots)}); VICARIUS needs exactly "
                          f"one, so {LINE_NOT_SAVED}.", HTTP_CONFLICT)
    match = VOLUME_ROOT.fullmatch(roots[0])
    if not match or match.group("share") != share:
        raise StoresError(f"The folder found for {share} is {roots[0]}, not /volume<N>/{share}; {LINE_NOT_SAVED}.",
                          HTTP_CONFLICT)
    return roots[0]


def api_place_status():
    """POST {place, status, initials, confirm}: set a server place active or read only; a place is never removed here."""
    host = _host()
    body = host._json_body()
    host._confirmed(body)
    initials = host._initials(body)
    status = body.get("status")
    if status not in SETTABLE_STATUSES:
        raise StoresError("The status must be active or read_only; a place is never removed from the settings here.")
    name = body.get("place")
    if not isinstance(name, str) or not PLACE_NAME_PATTERN.fullmatch(name.strip()):
        raise StoresError("Name the place by its name in the store settings, for example its share in lower case.")
    name = name.strip()
    layout = deps.layout()
    settings = _load(layout)
    if name not in {p.name for p in _server_places(settings)}:
        raise StoresError(f"No server place is named {name} in the store settings.", HTTP_NOT_FOUND)
    document = _document(settings)
    for entry in document.get(PLACES_SECTION, []):
        if isinstance(entry, dict) and entry.get("name") == name:
            entry["status"] = status
    _save(layout, settings, document, initials)
    return jsonify({"ok": True, "place": name, "status": status,
                    "line": f"{name} is now {'read only' if status == 'read_only' else 'active'}."})


def api_switch():
    """POST {layout_version, initials, confirm}: the layout new batches record; batches already made keep theirs."""
    host = _host()
    body = host._json_body()
    host._confirmed(body)
    initials = host._initials(body)
    version = _layout_version(body.get("layout_version"))
    layout = deps.layout()
    settings = _load(layout)
    try:
        records = deps.open_records()
    except StoresError:
        if version == LAYOUT_NEW:
            raise
        records = []   # back to the old places never waits on an unreadable driver: it is the safe direction
    refuse_recent_unversioned(records, deps.now_iso())
    if version == LAYOUT_NEW:
        _require_working_ready(host, layout, settings)
    words = "the new places" if version == LAYOUT_NEW else "the old places"
    if settings.layout_version_for_new_batches == version:
        return jsonify({"ok": True, "layout_version": version, "changed": False,
                        "line": f"New batches already use {words}."})
    document = _document(settings)
    document["layout_version_for_new_batches"] = version
    _save(layout, settings, document, initials)
    return jsonify({"ok": True, "layout_version": version, "changed": True,
                    "line": f"New batches now use {words}; batches already made keep the places their records name."})


def _wrapped(host, view):
    """The route through views.guarded (lock, admin mode), with a StoresError answered as its one sentence."""
    def inner():
        try:
            return view()
        except StoresError as exc:
            return jsonify({"error": str(exc)}), exc.status
    inner.__name__ = view.__name__
    inner.__doc__ = view.__doc__
    return host.guarded(inner)


def register(blueprint) -> dict:
    """Add the pane's four routes to the blueprint; the pane's title, template, admin flag, script and tab tip.

    Parameters:
        blueprint: the Atlas control panel blueprint (views.voyager_tools_bp).
    Returns:
        A copy of PANE.
    """
    host = _host()
    routes = ((URL_STATE, "stores_state", api_state, "GET"), (URL_PLACE, "stores_add_place", api_add_place, "POST"),
              (URL_STATUS, "stores_place_status", api_place_status, "POST"),
              (URL_SWITCH, "stores_switch", api_switch, "POST"))
    for rule, endpoint, view, method in routes:
        blueprint.add_url_rule(rule, endpoint, _wrapped(host, view), methods=[method])
    return dict(PANE)
