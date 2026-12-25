#!/usr/bin/env python3
"""
Module: tests/test_clean_second_pass_fixes.py
Purpose: The three faults the second review of the cleaners on the new
         places found, each pinned by the scenario that showed it:
         D2, a batch record whose fields have the wrong type is unreadable,
         never an exception: the scan answers and the click refuses;
         D6, while any batch record cannot be read or does not have the
         shape, no folder is offered by either cleaner, and the pane names
         the record in one sentence;
         D7, another turn that has chosen the same working copy, at any
         stage, refuses the folder.
Inputs:  made-up places, records and folders in a temporary folder
         (tests/places_fixture.py); the route harness of tests/test_views.py.
Outputs: unittest results; every temporary folder is removed in tearDown.

Run from the clone root:
    /usr/bin/python3 -m unittest tests.test_clean_second_pass_fixes -v
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLONE = HERE.parent
sys.path.insert(0, str(CLONE))
sys.path.insert(0, str(HERE))

from voyagertools import clean_workbench as cw  # noqa: E402
from voyagertools import views  # noqa: E402
from voyagertools import workbench_gates as wg  # noqa: E402
import places_fixture as pf  # noqa: E402
import test_views as tv  # noqa: E402
import test_views_new_places as tvn  # noqa: E402  (the route harness; its classes are not collected from here)

OTHER_BATCH = "batch_20261226-080012"
HOLD_WORDS = "so nothing can be cleaned until"

# D2: every field the cleaners read from a batch record, with the wrong values tried for it.
# Each setter takes the other record and puts the wrong value in one place.
NOT_A_LIST = {"a number": 7, "a string": "SCP_T3_2023ann", "null": None, "a dict": {"ids": []}, "true": True}
NOT_A_DICT = {"a number": 7, "a string": "x", "a list": [1], "true": True}
NOT_TEXT = {"a number": 7, "a list": ["/x"], "a dict": {"a": "/x"}, "true": True}


def _turn(record):
    return record["turns"][0]


FIELD_CASES = {
    "turns": (lambda r, v: r.update(turns=v), NOT_A_LIST),
    "turns[0]": (lambda r, v: r["turns"].__setitem__(0, v), {"a number": 7, "a string": "turn", "null": None,
                                                              "a list": [1]}),
    "select": (lambda r, v: _turn(r).update(select=v), NOT_A_DICT),
    "select.ids": (lambda r, v: _turn(r)["select"].update(ids=v), NOT_A_LIST),
    "select.ids[0]": (lambda r, v: _turn(r)["select"].update(ids=[v]), NOT_TEXT),
    "deposit_set": (lambda r, v: _turn(r).update(deposit_set=v), NOT_A_LIST),
    "deposit_set[0]": (lambda r, v: _turn(r)["deposit_set"].__setitem__(0, v), {"a number": 7, "a string": "x",
                                                                                 "null": None, "a list": [1]}),
    "deposit_set[0].readable_ids": (lambda r, v: _turn(r)["deposit_set"][0].update(readable_ids=v), NOT_A_LIST),
    "deposit_set[0].readable_ids[0]": (lambda r, v: _turn(r)["deposit_set"][0].update(readable_ids=[v]), NOT_TEXT),
    "deposit_set[0].processing_location": (lambda r, v: _turn(r)["deposit_set"][0].update(processing_location=v),
                                           NOT_TEXT),
    "shelf": (lambda r, v: _turn(r).update(shelf=v), {"a number": 7, "a string": "/x", "a list": ["/x"]}),
    "shelf value": (lambda r, v: _turn(r).update(shelf={"SCP_T3_3D": v}), NOT_TEXT),
    "deposit_dir": (lambda r, v: _turn(r).update(deposit_dir=v), NOT_TEXT),
    "Z": (lambda r, v: _turn(r).update(Z=v), NOT_TEXT),
    "X": (lambda r, v: _turn(r).update(X=v), NOT_TEXT),
    "copy_ids": (lambda r, v: _turn(r).update(copy_ids=v), {"a number": 7, "a string": "C1", "a dict": {}}),
    "copy_ids[0]": (lambda r, v: _turn(r).update(copy_ids=[v]), NOT_TEXT),
}


def every_wrong_record(base):
    """(field, what, record) for every field of FIELD_CASES and every wrong value tried for it."""
    for field, (setter, values) in FIELD_CASES.items():
        for what, value in values.items():
            record = copy.deepcopy(base)
            setter(record, copy.deepcopy(value))
            yield field, what, record


def other_record(build, transect="SCP_T3"):
    """A second, well formed batch record on the new places for another transect (no folder on disk)."""
    site, number = transect.split("_")
    name = build.layout.batch_folder_name(datetime(2026, 12, 26, 8, 0), [(site, number)], ["2023ann"], "LO")
    stage = build.layout.local_stage_folder(build.settings, "voyager1", name, transect).path
    folder = os.path.join(stage, transect + "_3D")
    turn = {"id": 1, "type": "tcrmp3d", "phase": 1, "status": "done", "transect_folder": transect, "X": stage,
            "select": {"ids": [f"{transect}_2023ann"]}, "shelf": {}, "deposit_dir": None, "Z": None,
            "copy_ids": [], "deposit_set": [{"transect": transect, "processing_location": folder,
                                             "readable_ids": [f"{transect}_2023ann"]}]}
    return {"batch_id": OTHER_BATCH, "lane": "voyager1", "layout_version": 2, "initials": "LO",
            "batch_folder": name, "status": "done", "turns": [turn]}


def not_live(_row):
    """No process holds any folder."""
    return False


class RecordShape(unittest.TestCase):
    """D2 at the one place records are judged: the shape check, the split and the library entry points."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vt-sp-")
        self.b = pf.NewBuild(self.tmp)
        self.same = {"frames/f1.tiff": {"kind": "f", "size": 10}}
        self.removed = []

    def tearDown(self):
        self.b.restore_env()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_well_formed_record_has_no_shape_fault(self):
        self.assertEqual(cw.batch_record_fault(self.b.batch), "")
        self.assertEqual(cw.batch_record_fault(other_record(self.b)), "")

    def test_every_wrong_type_of_every_field_is_a_shape_fault_naming_the_field(self):
        for field, what, record in every_wrong_record(other_record(self.b)):
            with self.subTest(field=field, value=what):
                fault = cw.batch_record_fault(record)
                self.assertTrue(fault, f"{field} as {what} passed the shape check")
                self.assertIn(field.split("[")[0].split(".")[-1].split(" ")[0], fault)

    def test_a_record_that_is_not_a_mapping_is_a_shape_fault(self):
        for what in ([], "batch", 7, None):
            with self.subTest(record=what):
                self.assertTrue(cw.batch_record_fault(what))

    def test_split_keeps_good_records_and_names_every_other(self):
        bad = other_record(self.b)
        bad["turns"] = 7
        marker = {cw.UNREADABLE_RECORD_KEY: "/runs/batch_x/batch.json", "error": "it is empty"}
        good, unreadable = cw.split_batch_records([self.b.batch, bad, marker, ["not", "a", "record"]])
        self.assertEqual(good, [self.b.batch])
        self.assertEqual([name for name, _why in unreadable],
                         [f"the record of {OTHER_BATCH}", "/runs/batch_x/batch.json", "an entry that is not a record"])

    def test_scan_of_the_library_holds_every_folder_and_never_raises(self):
        for field, what, record in every_wrong_record(other_record(self.b)):
            with self.subTest(field=field, value=what):
                found = cw.plan_new_builds(self.b.layout, self.b.settings, [record, self.b.batch], self.b.copies,
                                           lambda _p: self.same, lambda _p: self.same, not_live)
                self.assertTrue(found["folders"], found)
                self.assertFalse(any(f["deletable"] for f in found["folders"]), found)
                self.assertEqual(len(found["problems"]), 1, found["problems"])
                self.assertIn(HOLD_WORDS, found["problems"][0])

    def test_click_of_the_library_refuses_and_never_raises_another_error(self):
        for field, what, record in every_wrong_record(other_record(self.b)):
            with self.subTest(field=field, value=what):
                with self.assertRaises(cw.NewPlacesRefused) as caught:
                    cw.delete_new_build(self.b.folder, self.b.layout, self.b.settings, [record, self.b.batch],
                                        self.b.copies, lambda _p: self.same, lambda _p: self.same, not_live,
                                        self.removed.append)
                self.assertIn(HOLD_WORDS, str(caught.exception))
                self.assertEqual(self.removed, [])


class RunsFolderCase(tvn.NewPlacesCase):
    """The route harness reading batch records from a made-up runs folder with the panel's own reader."""

    def setUp(self):
        super().setUp()
        self.runs = Path(self.places_tmp) / "runs"
        self.runs.mkdir()
        self.saved_runs_dir = views.DRIVER_RUNS_DIR
        views.DRIVER_RUNS_DIR = self.runs
        views.deps.batch_records = views._batch_records_default
        self.write_record(self.build.batch)
        # The old stage folder of the harness, identical to its Shelf copy, so the old cleaner offers it.
        self.registry.upsert(tv.RID_DONE, {"processing_location": self.shelf}, "seed")
        self.remote[f"{tv.SHELF_PARENT}/{tv.FOLDER}"] = tv._walk(str(self.folder))

    def tearDown(self):
        views.DRIVER_RUNS_DIR = self.saved_runs_dir
        for path in self.runs.rglob("*"):
            if not path.is_symlink():
                path.chmod(0o755 if path.is_dir() else 0o644)
        super().tearDown()

    def write_record(self, record, batch_id=None) -> Path:
        """Write `record` (any JSON value) as <runs>/<batch id>/batch.json; returns the file."""
        folder = self.runs / (batch_id or record["batch_id"])
        folder.mkdir(exist_ok=True)
        path = folder / "batch.json"
        path.write_text(json.dumps(record), encoding="utf-8")
        return path

    def assert_scan_held(self, named: str, build_listed: bool = True):
        """The scan answers 200, offers no folder in any section, and names `named` in one hold sentence.

        build_listed False: the build's own record is the unreadable one, so no record names its folder.
        """
        data = self.scan()
        rows = data["folders"] + data["new_places"]["folders"]
        self.assertTrue(rows, data)
        self.assertEqual([r["path"] for r in rows if r["deletable"]], [], data)
        self.assertIn(str(self.folder), [r["path"] for r in data["folders"]])
        self.assertEqual(self.build.folder in [r["path"] for r in data["new_places"]["folders"]], build_listed)
        held = [p for p in data["problems"] if HOLD_WORDS in p]
        self.assertEqual(len(held), 1, data["problems"])
        self.assertIn(named, held[0])
        return held[0]

    def assert_click_refused(self, named: str):
        """A click on the new build and on the old folder answers 409 naming `named`, and both stay on disk."""
        for path in (self.build.folder, str(self.folder)):
            with self.subTest(path=path):
                r = self.delete(path)
                self.assertEqual(r.status_code, 409, r.get_json())
                self.assertIn(named, r.get_json()["error"])
                self.assertIn(HOLD_WORDS, r.get_json()["error"])
                self.assertTrue(os.path.isdir(path))

    def assert_good_scan(self):
        """Every record reads: the new build and the old folder are both offered."""
        data = self.scan()
        offered = [r["path"] for r in data["folders"] + data["new_places"]["folders"] if r["deletable"]]
        self.assertEqual(sorted(offered), sorted([str(self.folder), self.build.folder]), data)


class WrongShapeThroughTheRoutes(RunsFolderCase):
    """D2 through the routes: every wrong type of every field, at the scan and at the click."""

    def test_scan_answers_and_offers_nothing_for_every_wrong_field(self):
        for field, what, record in every_wrong_record(other_record(self.build)):
            with self.subTest(field=field, value=what):
                path = self.write_record(record, OTHER_BATCH)
                self.assert_scan_held(str(path))

    def test_click_after_a_good_scan_is_refused_for_every_wrong_field(self):
        self.assert_good_scan()
        for field, what, record in every_wrong_record(other_record(self.build)):
            with self.subTest(field=field, value=what):
                path = self.write_record(record, OTHER_BATCH)
                self.assert_click_refused(str(path))

    def test_the_build_s_own_record_with_a_wrong_field_holds_it_too(self):
        bad = copy.deepcopy(self.build.batch)
        bad["turns"][0]["select"]["ids"] = 7
        path = self.write_record(bad)
        self.assert_scan_held(str(path), build_listed=False)
        self.assert_click_refused(str(path))


class UnreadableRecordHoldsEverything(RunsFolderCase):
    """D6: a record that cannot be read refuses every folder of both cleaners, at the scan and at the click."""

    def spoil(self, kind: str) -> Path:
        """Make <runs>/batch_20261226-080012/batch.json unreadable in the way `kind` names; returns the file."""
        folder = self.runs / OTHER_BATCH
        folder.mkdir(exist_ok=True)
        path = folder / "batch.json"
        if kind == "not JSON":
            path.write_text("{ this is not json", encoding="utf-8")
        elif kind == "empty":
            path.write_text("", encoding="utf-8")
        elif kind == "a directory":
            path.mkdir()
        elif kind == "unreadable permissions":
            path.write_text(json.dumps(other_record(self.build)), encoding="utf-8")
            path.chmod(0)
        elif kind == "a dangling link":
            path.symlink_to(self.runs / "nowhere" / "batch.json")
        elif kind == "a JSON list":
            path.write_text("[1, 2]", encoding="utf-8")
        elif kind == "an object with no turns":
            path.write_text(json.dumps({"batch_id": OTHER_BATCH, "status": "done"}), encoding="utf-8")
        return path

    KINDS = ("not JSON", "empty", "a directory", "unreadable permissions", "a dangling link", "a JSON list",
             "an object with no turns")

    def reset(self):
        """Remove the spoiled record so the next case starts from a good runs folder."""
        folder = self.runs / OTHER_BATCH
        if (folder / "batch.json").exists() and not (folder / "batch.json").is_symlink():
            (folder / "batch.json").chmod(0o755 if (folder / "batch.json").is_dir() else 0o644)
        shutil.rmtree(folder, ignore_errors=True)

    def test_permissions_case_is_really_unreadable_here(self):
        path = self.spoil("unreadable permissions")
        self.assertFalse(os.access(path, os.R_OK), "this test runs with a user that reads every file")
        self.reset()

    def test_scan_offers_nothing_and_names_the_record(self):
        for kind in self.KINDS:
            with self.subTest(kind=kind):
                path = self.spoil(kind)
                sentence = self.assert_scan_held(str(path))
                self.assertIn("moved away by the owner", sentence)
                self.reset()

    def test_click_after_a_good_scan_is_refused_and_nothing_is_deleted(self):
        for kind in self.KINDS:
            with self.subTest(kind=kind):
                self.assert_good_scan()
                path = self.spoil(kind)
                self.assert_click_refused(str(path))
                self.reset()

    def test_a_readable_runs_folder_cleans_again(self):
        self.spoil("not JSON")
        self.reset()
        r = self.delete(self.build.folder)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertFalse(os.path.exists(self.build.folder))

    def test_twin_record_that_does_not_open_refuses_the_build(self):
        # Review scenario 1: a twin of the same minute naming the same batch folder holds broken JSON.
        folder = self.runs / (self.build.batch["batch_id"] + "-2")
        folder.mkdir()
        (folder / "batch.json").write_text("{", encoding="utf-8")
        self.assert_scan_held(str(folder / "batch.json"))
        self.assert_click_refused(str(folder / "batch.json"))

    def test_the_gates_refuse_every_folder_while_a_record_cannot_be_read(self):
        path = self.spoil("not JSON")
        deps = wg.Deps(workbench_root=str(self.workbench), excluded_roots={}, nas_host="storage-host",
                       source_roots=[], running_batch="", rows=[], jobs=[], uploads=[],
                       load_batch=lambda _bid: {}, nas_listing=lambda _p: {}, nas_sizes=lambda _p: {},
                       nas_project=lambda *_a: None, is_live=not_live, processes_inside=lambda _p: ([], 0),
                       layout=self.build.layout, places=self.build.settings,
                       list_batch_records=lambda: wg.load_batch_records(self.runs), copies=self.build.copies)
        listed = wg.list_batches(deps)
        self.assertIn(pf.BATCH_ID, [b["batch_id"] for b in listed])
        verdict = wg.check_folder(self.build.folder, deps)
        self.assertFalse(verdict["passed"])
        self.assertIn(str(path), verdict["checks"][0]["sentence"])
        self.assertIn(HOLD_WORDS, verdict["checks"][0]["sentence"])


class ChosenElsewhere(unittest.TestCase):
    """D7: another turn that names the same working copy at any stage refuses the folder, at scan and click."""

    STAGES = {
        "chosen at its sizing": {"status": "running", "stage": "sizing_deposit"},
        "copying": {"status": "running", "stage": "deposit"},
        "copied": {"status": "done", "stage": "verify_deposit"},
        "failed": {"status": "failed", "stage": "deposit"},
        "paused": {"status": "paused", "stage": "deposit"},
    }

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vt-sp7-")
        self.b = pf.NewBuild(self.tmp)
        self.same = {"frames/f1.tiff": {"kind": "f", "size": 10}}
        self.removed = []
        self.transect_folder = os.path.dirname(self.b.working)

    def tearDown(self):
        self.b.restore_env()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def other(self, stage: str, field: str):
        """Batch C, building the fixture's transect again, at `stage`, naming the working copy in `field` only."""
        record = other_record(self.b, pf.TRANSECT)
        turn = record["turns"][0]
        turn.update(status=self.STAGES[stage]["status"], stages={self.STAGES[stage]["stage"]: "started"})
        record["status"] = "running" if turn["status"] == "running" else turn["status"]
        values = {"deposit_dir": self.transect_folder, "Z": self.transect_folder,
                  "shelf": {pf.TRANSECT + "_3D": self.b.working}, "copy_ids": [pf.COPY_ID]}
        turn[field] = values[field]
        return record

    def assert_refused(self, record, needle):
        found = cw.plan_new_builds(self.b.layout, self.b.settings, [self.b.batch, record], self.b.copies,
                                   lambda _p: self.same, lambda _p: self.same, not_live)
        [folder] = [f for f in found["folders"] if f["path"] == self.b.folder]
        self.assertFalse(folder["deletable"], folder)
        self.assertIn(OTHER_BATCH, folder["detail"])
        self.assertIn(needle, folder["detail"])
        with self.assertRaises(cw.NewPlacesRefused) as caught:
            cw.delete_new_build(self.b.folder, self.b.layout, self.b.settings, [self.b.batch, record],
                                self.b.copies, lambda _p: self.same, lambda _p: self.same, not_live,
                                self.removed.append)
        self.assertIn(OTHER_BATCH, str(caught.exception))
        self.assertEqual(self.removed, [])

    def test_the_fixture_alone_is_offered(self):
        found = cw.plan_new_builds(self.b.layout, self.b.settings, [self.b.batch], self.b.copies,
                                   lambda _p: self.same, lambda _p: self.same, not_live)
        self.assertTrue(found["folders"][0]["deletable"], found)

    def test_another_turn_s_deposit_dir_refuses_at_every_stage(self):
        for stage in self.STAGES:
            with self.subTest(stage=stage):
                self.assert_refused(self.other(stage, "deposit_dir"), "deposit_dir")

    def test_another_turn_s_z_refuses_at_every_stage(self):
        for stage in self.STAGES:
            with self.subTest(stage=stage):
                self.assert_refused(self.other(stage, "Z"), "Z")

    def test_another_turn_s_shelf_refuses_at_every_stage(self):
        for stage in self.STAGES:
            with self.subTest(stage=stage):
                self.assert_refused(self.other(stage, "shelf"), "shelf")

    def test_another_turn_s_copy_ids_refuse_at_every_stage(self):
        for stage in self.STAGES:
            with self.subTest(stage=stage):
                self.assert_refused(self.other(stage, "copy_ids"), "copy_ids")

    def test_another_turn_of_the_same_batch_that_chose_it_refuses(self):
        batch = copy.deepcopy(self.b.batch)
        again = copy.deepcopy(batch["turns"][0])
        again.update(id=2, status="paused", transect_folder=pf.TRANSECT + "_turn002", shelf={}, copy_ids=[],
                     deposit_dir=self.transect_folder, Z=self.transect_folder)
        batch["turns"].append(again)
        found = cw.plan_new_builds(self.b.layout, self.b.settings, [batch], self.b.copies,
                                   lambda _p: self.same, lambda _p: self.same, not_live)
        [folder] = [f for f in found["folders"] if f["path"] == self.b.folder and f["turn_id"] == 1]
        self.assertFalse(folder["deletable"], folder)
        self.assertIn("turn 2", folder["detail"])

    def test_a_deposit_set_naming_this_local_folder_refuses(self):
        record = other_record(self.b)
        record["turns"][0]["deposit_set"][0]["processing_location"] = self.b.folder
        self.assert_refused(record, "processing_location")


class ChosenBetweenScanAndClick(tvn.NewPlacesCase):
    """D7 through the routes: batch C's record appears after a good scan; the click reads it and refuses."""

    def test_record_that_chose_the_working_copy_after_the_scan_refuses_the_click(self):
        [folder] = self.scan()["new_places"]["folders"]
        self.assertTrue(folder["deletable"], folder)
        chosen = other_record(self.build, pf.TRANSECT)
        chosen["status"] = "running"
        chosen["turns"][0].update(status="running", deposit_dir=os.path.dirname(self.build.working),
                                  Z=os.path.dirname(self.build.working))
        views.deps.batch_records = lambda: [self.build.batch, chosen]
        r = self.delete(self.build.folder)
        self.assertEqual(r.status_code, 409, r.get_json())
        self.assertIn(OTHER_BATCH, r.get_json()["error"])
        self.assertTrue(os.path.isdir(self.build.folder))


if __name__ == "__main__":
    unittest.main()
