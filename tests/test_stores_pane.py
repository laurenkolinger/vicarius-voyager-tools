#!/usr/bin/env python3
"""
Module: tests/test_stores_pane.py
Purpose: Tests of the Stores pane of the Atlas control panel
         (voyagertools/stores_pane.py, static/vt_stores.js,
         templates/voyager_tools/panes_stores.html): Add place (the volume
         found once, the write test before any save, the place appended to
         the end of its role's list, hostile share text and duplicates
         refused), the status of a place (active or read only, never removed),
         the switch for new batches (admin and confirm, refused to 2 without
         a passed write test on the working place, refused while a record made
         in the last minute lacks its layout version, never touching an open
         batch), the pane discovery by file name, and the initials seed of the
         page script under node.
Inputs:  a bare Flask app with the blueprint; a stand-in path library that
         reads and writes a made-up settings file in a temporary folder; a
         stand-in driver client; no network, no server, no real settings file.
Outputs: unittest results.

Run from the clone root:
    /usr/bin/python3 -m unittest tests.test_stores_pane -v
"""
from __future__ import annotations

import copy
import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Optional, Tuple

from flask import Flask

CLONE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CLONE))
VICARIUS_ROOT = os.environ.get("VICARIUS_ROOT", "/mnt/rip/vicarius_drive/vicarius")
for extra in (os.path.join(VICARIUS_ROOT, "_METADATA", "3d"),
              os.path.join(VICARIUS_ROOT, "modules", "manual_edit", "github_repo")):
    if extra not in sys.path:
        sys.path.append(extra)

from voyagertools import driver_client as dc  # noqa: E402
from voyagertools import stores_pane  # noqa: E402
from voyagertools import views  # noqa: E402

SCRIPT = CLONE / "static" / "vt_stores.js"
TEMPLATE = CLONE / "templates" / "voyager_tools" / "panes_stores.html"
NODE = shutil.which("node")
BASE = "/voyager-tools/api/stores"
NOW = "2026-12-25T02:00:00-04:00"

# The made-up places of the design's test section (14.2): no real share appears here.
FIXTURE = {
    "format_version": 2,
    "program": "TCRMP",
    "layout_version_for_new_batches": 1,
    "local": [{"name": "tear_processing", "kind": "local", "root": "/tmp/nowhere/processing", "reserve_gb": 200,
               "status": "active"}],
    "places": [
        {"name": "working_test", "kind": "server", "share": "Working_TEST", "root": "/volume91/Working_TEST",
         "reserve_gb": 10000, "status": "active"},
        {"name": "archivea_test", "kind": "server", "share": "ArchiveA_TEST", "root": "/volume92/ArchiveA_TEST",
         "reserve_gb": 1000, "status": "active"},
        {"name": "archivep_test", "kind": "server", "share": "ArchiveP_TEST", "root": "/volume94/ArchiveP_TEST",
         "reserve_gb": 1000, "status": "active"},
    ],
    "stores": {
        "working": {"places": ["working_test"], "transect_estimate_gb": 555},
        "finished": {"places": ["archivea_test"], "fill": "in_order", "transect_estimate_gb": 343},
        "products": {"places": ["archivep_test"], "transect_estimate_gb": 72},
        "dropbox": {"places": []}, "cold": {"places": []}, "sketchfab": {"places": []},
    },
    "raw_video": [], "old_places": [],
    "room_chips": {"amber_under_transects": 10, "red_under_transects": 3},
    "aliases": {}, "saved_at": "2026-12-24 22:00:00 AST", "saved_by": "LO",
}
NEW_SHARE = "ArchiveB_TEST"
NEW_ROOT = "/volume93/ArchiveB_TEST"
GB = 1_000_000_000


# --- the stand-in path library (the names and types of task S1's interface) ---------------

class FakeLayout:
    """Stands in for layout3d: load_settings, save_settings, store_places, store_estimate_gb, Place, LayoutError."""

    SERVER_STORES = ("working", "finished", "products")
    STORES = ("working", "finished", "products", "dropbox", "cold", "sketchfab")

    class LayoutError(ValueError):
        """The library's refusal."""

    @dataclass(frozen=True)
    class Place:
        name: str
        group: str
        kind: str
        root: str
        share: Optional[str]
        program: str
        status: str
        reserve_gb: int
        vault_label: Optional[str]
        roles: Tuple[str, ...]

    @dataclass(frozen=True)
    class Settings:
        program: str
        layout_version_for_new_batches: int
        places: tuple
        document: dict = field(compare=False, default_factory=dict)
        source_path: Optional[str] = field(default=None, compare=False)
        source_sha256: Optional[str] = field(default=None, compare=False)

    def __init__(self, path: str, copy_places=()):
        self.path = path
        self.saves = []
        self.copy_places = set(copy_places)

    def load_settings(self, path: Optional[str] = None):
        """Read the made-up file; refuse format 1 and a store naming an unknown place, like the library."""
        target = path or self.path
        with open(target, "rb") as fh:
            raw = fh.read()
        data = json.loads(raw.decode("utf-8"))
        if data.get("format_version") != 2:
            raise self.LayoutError(f"The places settings file {target} is format 1.")
        names = [p["name"] for p in data["places"]]
        if len(names) != len(set(names)):
            raise self.LayoutError(f"The places settings file {target} names a place twice in places.")
        places = []
        for entry in data["places"]:
            roles = tuple(s for s, spec in data["stores"].items() if entry["name"] in spec.get("places", []))
            places.append(self.Place(entry["name"], "places", entry["kind"], entry["root"], entry.get("share"),
                                     data["program"], entry["status"], entry["reserve_gb"], None, roles))
        for store, spec in data["stores"].items():
            for name in spec.get("places", []):
                if name not in names:
                    raise self.LayoutError(f"The places settings file {target}: stores.{store} names {name}, "
                                           "which is not a place.")
        return self.Settings(data["program"], data["layout_version_for_new_batches"], tuple(places), data,
                             target, hashlib.sha256(raw).hexdigest())

    def save_settings(self, settings, initials, path=None, *, current_copy_places=None):
        """Write the document; refuse a changed file and a removed place a copies line names."""
        target = path or settings.source_path
        with open(target, "rb") as fh:
            if hashlib.sha256(fh.read()).hexdigest() != settings.source_sha256:
                raise self.LayoutError(f"The places settings file {target} changed since it was read.")
        named = set(current_copy_places if current_copy_places is not None else self.copy_places)
        kept = {p.name for p in settings.places}
        for name in sorted(named - kept):
            raise self.LayoutError(f"The place {name} is named by a current copies line and cannot be removed.")
        document = dict(settings.document, saved_by=initials, saved_at="2026-12-25 02:00:00 AST")
        with open(target, "w", encoding="utf-8") as fh:
            json.dump(document, fh, indent=2)
        self.saves.append(initials)

    def store_places(self, settings, store, program="TCRMP"):
        """The places a store lists, in file order."""
        by_name = {p.name: p for p in settings.places}
        return tuple(by_name[n] for n in settings.document["stores"][store]["places"])

    def store_estimate_gb(self, settings, store):
        """The store's transect estimate."""
        return int(settings.document["stores"][store].get("transect_estimate_gb", 0))


# --- the stand-in driver client ----------------------------------------------------------------

class FakeClient:
    """Stands in for DriverClient: records calls and answers the two store calls and the status."""

    def __init__(self, readings=None, status=None, errors=None):
        self.calls = []
        self.lane = dc.LANE
        self.readings = readings if readings is not None else []
        self.status_answer = status or {"batch": None}
        self.errors = errors or {}

    def _call(self, name, *args):
        self.calls.append((name, self.lane) + args)
        if name in self.errors:
            raise self.errors[name]

    def stores(self):
        self._call("stores")
        return {"readings": self.readings, "reports": [], "settings_error": None}

    def write_test(self, place, initials):
        self._call("write_test", place, initials)
        return {"place": place, "write_test": "passed"}

    def status(self):
        self._call("status")
        return self.status_answer


def reading(place, free_gb=20000, write_test="passed", error=None):
    """One driver reading of a made-up place."""
    return {"place": place, "root": "", "free_bytes": None if error else free_gb * GB,
            "total_bytes": None if error else 40000 * GB, "read_at": NOW, "error": error,
            "write_test": write_test, "write_test_at": NOW, "stale": False}


class StoresCase(unittest.TestCase):
    """A bare app with the blueprint, the stand-in library on a temporary copy of the made-up file."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vt_stores_test_")
        self.path = os.path.join(self.tmp, "places3d.json")
        self.write_fixture(FIXTURE)
        self.layout = FakeLayout(self.path)
        self.admin = True
        self.locked = False
        self.client_fake = FakeClient([reading("working_test"), reading("archivea_test"), reading("archivep_test")])
        self.found = {NEW_SHARE: [NEW_ROOT]}
        self.tested = []
        self.test_result = "passed"
        self.open_records = []
        self._saved_views = {k: getattr(views.deps, k) for k in vars(views.deps)}
        self._saved_pane = {k: getattr(stores_pane.deps, k) for k in vars(stores_pane.deps)}
        views.deps.is_admin = lambda: self.admin
        views.deps.is_locked = lambda: self.locked
        views.deps.driver_client = lambda: self.client_fake
        p = stores_pane.deps
        p.layout = lambda: self.layout
        p.find_share_roots = lambda share: list(self.found.get(share, []))
        p.candidate_write_test = self.fake_candidate_test
        p.open_records = lambda: list(self.open_records)
        p.now_iso = lambda: NOW
        app = Flask(__name__)
        app.secret_key = "test"
        app.register_blueprint(views.voyager_tools_bp)
        self.http = app.test_client()

    def tearDown(self):
        for key, value in self._saved_views.items():
            setattr(views.deps, key, value)
        for key, value in self._saved_pane.items():
            setattr(stores_pane.deps, key, value)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_fixture(self, data):
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)

    def fixture(self):
        with open(self.path, encoding="utf-8") as fh:
            return json.load(fh)

    def file_bytes(self):
        with open(self.path, "rb") as fh:
            return fh.read()

    def fake_candidate_test(self, place):
        self.tested.append(place)
        return {"place": place.name, "write_test": self.test_result,
                "error": None if self.test_result == "passed" else "read back differs"}

    def add(self, **over):
        body = {"share": NEW_SHARE, "reserve_gb": 1000, "role": "finished", "initials": "lo", "confirm": True}
        body.update(over)
        return self.http.post(BASE + "/place", json=body)

    def switch(self, **over):
        body = {"layout_version": 2, "initials": "LO", "confirm": True}
        body.update(over)
        return self.http.post(BASE + "/switch", json=body)


class AddPlace(StoresCase):
    def test_add_place_appends_in_order(self):
        r = self.add()
        self.assertEqual(r.status_code, 200, r.get_json())
        data = self.fixture()
        self.assertEqual(data["stores"]["finished"]["places"], ["archivea_test", "archiveb_test"])
        entry = data["places"][-1]
        self.assertEqual((entry["name"], entry["share"], entry["root"], entry["reserve_gb"], entry["status"]),
                         ("archiveb_test", NEW_SHARE, NEW_ROOT, 1000, "active"))
        self.assertEqual(r.get_json()["position"], 2)
        self.assertEqual(self.layout.saves, ["LO"])
        # a second new place goes after it, never before
        self.found["ArchiveC_TEST"] = ["/volume96/ArchiveC_TEST"]
        self.assertEqual(self.add(share="ArchiveC_TEST").status_code, 200)
        self.assertEqual(self.fixture()["stores"]["finished"]["places"],
                         ["archivea_test", "archiveb_test", "archivec_test"])

    def test_add_place_runs_write_test_and_saves_only_on_pass(self):
        before = self.file_bytes()
        self.test_result = "failed"
        r = self.add()
        self.assertEqual(r.status_code, 409)
        self.assertIn("write test", r.get_json()["error"])
        self.assertIn("nothing was saved", r.get_json()["error"])
        self.assertEqual(self.file_bytes(), before)
        self.assertEqual(self.layout.saves, [])
        self.assertEqual([p.root for p in self.tested], [NEW_ROOT])
        # a test that cannot run at all saves nothing either
        def broken(place):
            raise stores_pane.StoresError("The driver's login was refused.", 502)
        stores_pane.deps.candidate_write_test = broken
        self.assertEqual(self.add().status_code, 502)
        self.assertEqual(self.file_bytes(), before)
        # a pass saves, and the test ran on the candidate before the file changed
        stores_pane.deps.candidate_write_test = self.fake_candidate_test
        self.test_result = "passed"
        self.assertEqual(self.add().status_code, 200)
        self.assertEqual(self.layout.saves, ["LO"])

    def test_add_place_volume_found_once(self):
        before = self.file_bytes()
        self.found[NEW_SHARE] = ["/volume93/ArchiveB_TEST", "/volume97/ArchiveB_TEST"]
        r = self.add()
        self.assertEqual(r.status_code, 409)
        self.assertIn("/volume93/ArchiveB_TEST", r.get_json()["error"])
        self.assertIn("/volume97/ArchiveB_TEST", r.get_json()["error"])
        self.found[NEW_SHARE] = []
        self.assertEqual(self.add().status_code, 404)
        self.found[NEW_SHARE] = ["/volume93/SomethingElse"]
        self.assertEqual(self.add().status_code, 409)
        self.assertEqual(self.tested, [])
        self.assertEqual(self.file_bytes(), before)

    def test_duplicate_place_refused(self):
        before = self.file_bytes()
        self.found["archivea_test"] = ["/volume92/archivea_test"]
        for share in ("ArchiveA_TEST", "archivea_test", "ARCHIVEA_TEST"):
            with self.subTest(share=share):
                self.found[share] = ["/volume92/" + share]
                r = self.add(share=share)
                self.assertEqual(r.status_code, 409)
                self.assertIn("already", r.get_json()["error"])
        self.assertEqual(self.tested, [])
        self.assertEqual(self.file_bytes(), before)

    def test_hostile_share_text_refused(self):
        before = self.file_bytes()
        # The last three pass the share pattern, but the place name made from them (lower case) breaks the
        # library's and the driver's name rule: lower-case letters, digits and underscore, a letter first.
        for share in ("Archive\nB", "..", "../ArchiveB", "Archive/B", "Archive B", "", "   ", "A" * 80,
                      "Archive\x00B", "-rf", 7, None, ["ArchiveB_TEST"], "Archive-11", "Archive.11", "11Archive"):
            with self.subTest(share=share):
                if isinstance(share, str):
                    self.found[share] = ["/volume97/" + share]
                r = self.add(share=share)
                self.assertEqual(r.status_code, 400, r.get_json())
                self.assertNotIn("\n", r.get_json()["error"])
        for over in ({"reserve_gb": -1}, {"reserve_gb": "1000"}, {"reserve_gb": True}, {"reserve_gb": 10 ** 9},
                     {"role": "dropbox"}, {"role": "Working"}, {"initials": "L0"}, {"confirm": False}):
            with self.subTest(over=over):
                self.assertEqual(self.add(**over).status_code, 400)
        self.assertEqual(self.tested, [])
        self.assertEqual(self.file_bytes(), before)

    def test_add_place_driver_refusing_the_place_answers_one_sentence(self):
        """A ValueError from the driver's write test (its own rules on a place) is one sentence, never Flask's 500 page."""
        before = self.file_bytes()

        def refuses(place):
            raise ValueError(f"place name {place.name!r} does not match the driver's place name rule")
        stores_pane.deps.candidate_write_test = refuses
        r = self.add()
        self.assertEqual(r.status_code, 409)
        error = r.get_json()["error"]
        self.assertIn(NEW_ROOT, error)
        self.assertIn("nothing was saved", error)
        self.assertNotIn("\n", error)
        self.assertEqual(self.file_bytes(), before)
        self.assertEqual(self.layout.saves, [])

    def test_add_place_tells_the_driver_after_saving(self):
        self.assertEqual(self.add().status_code, 200)
        self.assertIn(("write_test", dc.LANE, "archiveb_test", "LO"), self.client_fake.calls)


class PlaceStatus(StoresCase):
    def status(self, **over):
        body = {"place": "archivea_test", "status": "read_only", "initials": "LO", "confirm": True}
        body.update(over)
        return self.http.post(BASE + "/place/status", json=body)

    def test_place_named_by_copy_line_only_read_only(self):
        self.layout.copy_places = {"archivea_test"}
        r = self.status()
        self.assertEqual(r.status_code, 200, r.get_json())
        entry = next(p for p in self.fixture()["places"] if p["name"] == "archivea_test")
        self.assertEqual(entry["status"], "read_only")
        self.assertEqual(self.fixture()["stores"]["finished"]["places"], ["archivea_test"])
        for word in ("old", "removed", "gone", ""):
            with self.subTest(status=word):
                self.assertEqual(self.status(status=word).status_code, 400)
        # the pane offers no removal at all
        self.assertEqual(self.http.delete(BASE + "/place", json={"place": "archivea_test"}).status_code, 405)
        self.assertEqual(self.status(status="active").status_code, 200)
        entry = next(p for p in self.fixture()["places"] if p["name"] == "archivea_test")
        self.assertEqual(entry["status"], "active")

    def test_unknown_place_refused(self):
        r = self.status(place="nowhere_test")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.status(place="tear_processing").status_code, 404)


class Switch(StoresCase):
    def test_switch_needs_admin_and_confirm(self):
        before = self.file_bytes()
        self.admin = False
        self.assertEqual(self.switch().status_code, 401)
        self.admin = True
        self.assertEqual(self.switch(confirm=False).status_code, 400)
        self.assertEqual(self.switch(confirm="yes").status_code, 400)
        self.assertEqual(self.switch(initials="").status_code, 400)
        for value in (3, 0, "2", True, None, 2.0):
            with self.subTest(value=value):
                self.assertEqual(self.switch(layout_version=value).status_code, 400)
        self.locked = True
        self.assertEqual(self.switch().status_code, 423)
        self.assertEqual(self.file_bytes(), before)
        self.locked = False
        r = self.switch()
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.fixture()["layout_version_for_new_batches"], 2)
        r = self.switch(layout_version=1)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.fixture()["layout_version_for_new_batches"], 1)

    def test_switch_to_2_refused_without_passed_write_test(self):
        before = self.file_bytes()
        for result in ("failed", None):
            with self.subTest(write_test=result):
                self.client_fake.readings = [reading("working_test", write_test=result)]
                r = self.switch()
                self.assertEqual(r.status_code, 409)
                self.assertIn("Working_TEST", r.get_json()["error"])
        self.client_fake.readings = []
        self.assertEqual(self.switch().status_code, 409)
        self.client_fake.errors = {"stores": dc.DriverError("The driver on port 5093 did not answer: refused.",
                                                            unreachable=True)}
        self.assertEqual(self.switch().status_code, 502)
        self.assertEqual(self.file_bytes(), before)
        # an empty working list refuses the switch to 2 too
        data = copy.deepcopy(FIXTURE)
        data["stores"]["working"]["places"] = []
        self.write_fixture(data)
        self.client_fake.errors = {}
        self.client_fake.readings = [reading("working_test")]
        r = self.switch()
        self.assertEqual(r.status_code, 409)
        self.assertIn("working", r.get_json()["error"])
        # the switch back to 1 needs no write test
        data["layout_version_for_new_batches"] = 2
        self.write_fixture(data)
        self.assertEqual(self.switch(layout_version=1).status_code, 200)

    def test_switch_never_changes_open_batches(self):
        batch = {"kind": "batch", "id": "batch_20261225-010000", "created_at": "2026-12-25T01:00:00-04:00",
                 "layout_version": 1}
        self.open_records = [batch]
        snapshot = copy.deepcopy(batch)
        r = self.switch()
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(batch, snapshot)
        writes = [c for c in self.client_fake.calls if c[0] not in ("stores", "status")]
        self.assertEqual(writes, [])
        data = self.fixture()
        changed = {k for k in FIXTURE if FIXTURE[k] != data.get(k)} - {"saved_at", "saved_by"}
        self.assertEqual(changed, {"layout_version_for_new_batches"})

    def test_switch_refused_while_new_record_lacks_layout_version(self):
        before = self.file_bytes()
        self.open_records = [{"kind": "batch", "id": "batch_20261225-015930", "created_at": "2026-12-25T01:59:30-04:00"}]
        r = self.switch()
        self.assertEqual(r.status_code, 409)
        self.assertIn("batch_20261225-015930", r.get_json()["error"])
        self.assertEqual(self.file_bytes(), before)
        # older than a minute, or carrying its version: no longer in the way
        self.open_records = [{"kind": "batch", "id": "b1", "created_at": "2026-12-25T01:58:00-04:00"},
                             {"kind": "job", "id": "j1", "created_at": "2026-12-25T01:59:50-04:00",
                              "layout_version": 1}]
        self.assertEqual(self.switch().status_code, 200)

    def test_switch_refused_for_a_batch_stamped_the_driver_way(self):
        """The driver stamps created_at as 'YYYY-MM-DD HH:MM AST' (driver/state.py ast_now), seconds cut off."""
        before = self.file_bytes()
        self.open_records = [{"kind": "voyager1 batch", "id": "batch_d1", "created_at": "2026-12-25 02:00 AST"}]
        r = self.switch()
        self.assertEqual(r.status_code, 409, r.get_json())
        self.assertIn("batch_d1", r.get_json()["error"])
        # made at 01:59:59 at the latest, 31 s before now: the minute's rounding is covered
        stores_pane.deps.now_iso = lambda: "2026-12-25T02:00:30-04:00"
        self.open_records = [{"kind": "voyager1 batch", "id": "batch_d2", "created_at": "2026-12-25 01:59 AST"}]
        self.assertEqual(self.switch().status_code, 409)
        self.assertEqual(self.file_bytes(), before)
        # made at 01:58:59 at the latest, more than a minute before now: no longer in the way
        self.open_records = [{"kind": "voyager1 batch", "id": "batch_d3", "created_at": "2026-12-25 01:58 AST"}]
        self.assertEqual(self.switch().status_code, 200)

    def test_switch_refused_while_an_unversioned_record_has_no_readable_time(self):
        """A record with no layout_version and no time the pane can read holds the switch (fail closed)."""
        before = self.file_bytes()
        for record in ({"kind": "voyager2 batch", "id": "batch_n1"},
                       {"kind": "voyager2 batch", "id": "batch_n2", "created_at": "Christmas morning"},
                       {"kind": "manual edit job", "id": "job_n3", "created_at": 1766642400},
                       {"kind": "manual edit job", "id": "job_n4", "created_at": "2026-12-25T02:05:00-04:00"}):
            with self.subTest(record=record["id"]):
                self.open_records = [record]
                r = self.switch()
                self.assertEqual(r.status_code, 409, r.get_json())
                self.assertIn(record["id"], r.get_json()["error"])
                self.assertNotIn("\n", r.get_json()["error"])
        self.assertEqual(self.file_bytes(), before)
        # the same records carrying their layout version are no longer in the way
        self.open_records = [{"kind": "voyager2 batch", "id": "batch_n1", "layout_version": 1}]
        self.assertEqual(self.switch().status_code, 200)

    def test_switch_back_to_1_never_waits_on_the_driver(self):
        data = copy.deepcopy(FIXTURE)
        data["layout_version_for_new_batches"] = 2
        self.write_fixture(data)

        def unreadable():
            raise stores_pane.StoresError("The driver on port 5093 did not answer: refused.", 502)
        stores_pane.deps.open_records = unreadable
        self.assertEqual(self.switch().status_code, 502)
        r = self.switch(layout_version=1)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.fixture()["layout_version_for_new_batches"], 1)

    def test_layout1_switch_stays_1_until_pressed(self):
        before = self.file_bytes()
        r = self.http.get(BASE)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["settings"]["layout_version_for_new_batches"], 1)
        self.assertEqual(self.file_bytes(), before)
        self.assertEqual(self.layout.saves, [])


class Reads(StoresCase):
    def test_state_lists_finished_in_fill_order_with_receiver(self):
        data = copy.deepcopy(FIXTURE)
        data["places"].insert(2, {"name": "archiveb_test", "kind": "server", "share": "ArchiveB_TEST",
                                  "root": NEW_ROOT, "reserve_gb": 1000, "status": "active"})
        data["stores"]["finished"]["places"] = ["archivea_test", "archiveb_test"]
        self.write_fixture(data)
        # archivea: 1,400 GB free, reserve 1,000: 1,400 - 343 x 1.25 < 1,000, so archiveb receives
        self.client_fake.readings = [reading("working_test"), reading("archivea_test", free_gb=1400),
                                     reading("archiveb_test", free_gb=9000)]
        body = self.http.get(BASE).get_json()
        names = [p["name"] for p in body["finished"]]
        self.assertEqual(names, ["archivea_test", "archiveb_test"])
        self.assertEqual([p["receiving"] for p in body["finished"]], [False, True])
        # an unreadable first place pauses: nothing receives, and the line names it
        self.client_fake.readings = [reading("archivea_test", error="lost link"), reading("archiveb_test")]
        body = self.http.get(BASE).get_json()
        self.assertEqual([p["receiving"] for p in body["finished"]], [False, False])
        self.assertIn("ArchiveA_TEST", body["finished_line"])

    def test_state_without_driver_still_shows_settings(self):
        self.client_fake.errors = {"stores": dc.DriverError("The driver on port 5093 did not answer: refused.",
                                                            unreachable=True)}
        r = self.http.get(BASE)
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertIn("did not answer", body["cards_error"])
        self.assertEqual(body["stores"]["working"], ["working_test"])

    def test_broken_settings_answers_one_sentence(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write('{"format_version": 1}')
        r = self.http.get(BASE)
        self.assertEqual(r.status_code, 200)
        self.assertIn("format 1", r.get_json()["settings_error"])
        self.assertEqual(self.add().status_code, 409)
        self.assertEqual(self.switch().status_code, 409)

    def test_gates_on_every_route(self):
        routes = (("get", BASE), ("post", BASE + "/place"), ("post", BASE + "/place/status"),
                  ("post", BASE + "/switch"))
        self.admin = False
        for method, path in routes:
            with self.subTest(path=path):
                r = getattr(self.http, method)(path, **({"json": {}} if method == "post" else {}))
                self.assertEqual(r.status_code, 401)
        self.assertEqual(self.client_fake.calls, [])


class FakeAnswer:
    """A urllib answer holding one body."""

    def __init__(self, body: bytes):
        self.body = body

    def read(self, size=-1):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """A urllib opener that records each request and answers one JSON object."""

    def __init__(self, answer):
        self.requests = []
        self.answer = answer

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        return FakeAnswer(json.dumps(self.answer).encode("utf-8"))


class ClientCalls(unittest.TestCase):
    def test_stores_reads_the_route(self):
        opener = FakeOpener({"readings": [], "reports": [], "settings_error": None})
        client = dc.DriverClient("http://127.0.0.1:5093", opener=opener)
        self.assertEqual(client.stores()["readings"], [])
        request, timeout = opener.requests[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertTrue(request.full_url.startswith("http://127.0.0.1:5093/api/stores?"))
        self.assertEqual(timeout, dc.STORES_TIMEOUT_S)

    def test_write_test_posts_place_and_initials(self):
        opener = FakeOpener({"place": "archivea_test", "write_test": "passed"})
        client = dc.DriverClient("http://127.0.0.1:5093", opener=opener)
        self.assertEqual(client.write_test("archivea_test", "LO")["write_test"], "passed")
        request, timeout = opener.requests[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertIn("/api/stores/write-test?", request.full_url)
        self.assertEqual(json.loads(request.data), {"place": "archivea_test", "initials": "LO"})
        self.assertEqual(timeout, dc.WRITE_TEST_TIMEOUT_S)
        for place, initials in (("", "LO"), ("x" * 64, "LO"), ("archivea_test", ""), (7, "LO")):
            with self.subTest(place=place, initials=initials):
                with self.assertRaises(dc.DriverError):
                    client.write_test(place, initials)
        self.assertEqual(len(opener.requests), 1)


class Discovery(unittest.TestCase):
    def test_panes_discovered_by_glob(self):
        tmp = tempfile.mkdtemp(prefix="vt_panes_test_")
        try:
            pkg = Path(tmp) / "vt_fake_panes"
            pkg.mkdir()
            (pkg / "__init__.py").write_text("")
            pane = textwrap.dedent('''
                def register(blueprint):
                    """Stand-in pane."""
                    return {{"key": "{key}", "title": "{title}", "template": "voyager_tools/x.html",
                             "admin": True, "script": "{key}.js", "tip": "Show {title}."}}
            ''')
            (pkg / "zeta_pane.py").write_text(pane.format(key="zeta", title="Zeta"))
            (pkg / "alpha_pane.py").write_text(pane.format(key="alpha", title="Alpha"))
            (pkg / "helper.py").write_text("raise RuntimeError('not a pane')\n")
            sys.path.insert(0, tmp)
            found = views.discover_panes(pkg, "vt_fake_panes", object())
            self.assertEqual([p["key"] for p in found], ["alpha", "zeta"])
            (pkg / "bad_pane.py").write_text("def register(blueprint):\n    return {'key': 'Bad Key'}\n")
            importlib.invalidate_caches()
            with self.assertRaises(RuntimeError):
                views.discover_panes(pkg, "vt_fake_panes", object())
        finally:
            sys.path.remove(tmp) if tmp in sys.path else None
            for name in [m for m in sys.modules if m.startswith("vt_fake_panes")]:
                del sys.modules[name]
            shutil.rmtree(tmp, ignore_errors=True)

    def test_real_panes_include_stores_and_reach_the_page(self):
        keys = [p["key"] for p in views.PANES]
        self.assertIn("stores", keys)
        self.assertIn(stores_pane.PANE["script"], views.PANEL_SCRIPTS)
        app = Flask(__name__)
        app.secret_key = "test"
        app.register_blueprint(views.voyager_tools_bp)
        saved = (views.deps.is_admin, views.deps.is_locked)
        views.deps.is_admin, views.deps.is_locked = (lambda: True), (lambda: False)
        try:
            with app.test_request_context():
                payload = views.fragment_payload()
        finally:
            views.deps.is_admin, views.deps.is_locked = saved
        self.assertIn('data-vt-tab="stores"', payload["html"])
        self.assertIn('id="vt-stores"', payload["html"])
        self.assertTrue(any(s.split("?")[0].endswith("/vt_stores.js") for s in payload["scripts"]))


class TemplateRules(unittest.TestCase):
    def test_every_field_has_a_tooltip(self):
        text = TEMPLATE.read_text(encoding="utf-8")
        import re
        for match in re.finditer(r'<label for="([^"]+)"', text):
            after = text[match.end():match.end() + 600]
            with self.subTest(field=match.group(1)):
                self.assertIn('class="tip"', after.split("</dt>")[0])
        for word in ("Space Mono", "UVI", " land", "—", "–"):
            self.assertNotIn(word, text)


@unittest.skipUnless(NODE, "node is not installed on this box")
class Script(unittest.TestCase):
    def run_node(self, body):
        script = ("const h = require(" + json.dumps(str(SCRIPT)) + ");\n"
                  "const out = (function () {\n" + body + "\n})();\nprocess.stdout.write(JSON.stringify(out));\n")
        done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30)
        if done.returncode != 0:
            raise AssertionError("node failed: " + done.stderr[-1500:])
        return json.loads(done.stdout)

    def test_initials_seeded_from_parameter(self):
        out = self.run_node('return [h.initialsSeed("?initials=ab", "CD"), h.initialsSeed("?x=1&initials=xyz", ""),'
                            ' h.initialsSeed("?initials=toolong", "cd"), h.initialsSeed("", "ef"),'
                            ' h.initialsSeed("?initials=%3Cb%3E", ""), h.initialsSeed("", "")];')
        self.assertEqual(out, ["AB", "XYZ", "CD", "EF", "", ""])

    def test_chip_classes_exist_in_the_shared_stylesheet(self):
        css = (CLONE / "static" / "vicarius_roles.css").read_text(encoding="utf-8")
        for role in self.run_node('return ["green", "amber", "red", "x"].map(function (c) {'
                                  ' return /chip ([a-z-]+)/.exec(h.cardHtml({chip: c}))[1]; });'):
            self.assertIn(".chip." + role, css)

    def test_hostile_text_is_escaped(self):
        out = self.run_node('return h.cardHtml({place: "<img src=x>", share: "<b>", chip: "red", roles: ["working"],'
                            ' sentence: "<script>", transects_fit: 2});')
        self.assertNotIn("<img", out)
        self.assertNotIn("<script>", out)

    def test_add_body_shape(self):
        out = self.run_node('return h.addBody(" ArchiveB_TEST ", "1000", "finished", "lo");')
        self.assertEqual(out, {"share": "ArchiveB_TEST", "reserve_gb": 1000, "role": "finished", "initials": "LO",
                               "confirm": True})
        self.assertIsNone(self.run_node('return h.addBody("X", "ten", "finished", "LO");'))


if __name__ == "__main__":
    unittest.main()
