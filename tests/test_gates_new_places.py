#!/usr/bin/env python3
"""
Module: tests/test_gates_new_places.py
Purpose: The six clearing checks of voyagertools.workbench_gates on a
         Voyager 1 build of the new places: the folder is placed by the path
         library and the batch record (never by the old
         batch_*/turnNNN shape), and its frames are compared with the working
         copy the copies index gives, not with a Shelf folder. Unreadable
         places settings refuse; an old build reads as before.
Inputs:  made-up places and folders in a temporary folder (tests/places_fixture.py), fake readers.
Outputs: unittest results; every temporary folder is removed in tearDown.

Run from the clone root:
    /usr/bin/python3 -m unittest tests.test_gates_new_places -v
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from voyagertools import clean_workbench as cw  # noqa: E402
from voyagertools import workbench_gates as wg  # noqa: E402
import places_fixture as pf  # noqa: E402

HOST = "storage-host"


class NewBuildCase(unittest.TestCase):
    """One made-up build on the new places with its deposit verified, and the gates' Deps over it."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vt-gn-")
        self.b = pf.NewBuild(self.tmp)
        Path(self.b.folder, "SCP_T2_2023_2024.psx").write_text("<document/>", encoding="utf-8")
        stamp = datetime.fromtimestamp(time.time(), wg.AST).strftime(wg.DEPOSIT_STAMP_FORMAT)
        self.b.turn["verify"] = {"deposit": {"per_folder": {"SCP_T2_3D": {"passed": True, "mode": "strict",
                                                                          "checked_at": stamp}}}}
        self.asked = []
        frames = wg.local_listing(os.path.join(self.b.folder, "frames"))

        def listing(path):
            self.asked.append(path)
            return dict(frames) if path == f"{self.b.working}/frames" else {}

        self.deps = wg.Deps(
            workbench_root=os.path.join(self.tmp, "rip", "driver_staging"), excluded_roots={}, nas_host=HOST,
            source_roots=[], running_batch="", rows=[], jobs=[], uploads=[],
            load_batch=lambda _bid: self.b.batch, nas_listing=listing, nas_sizes=lambda _p: {},
            nas_project=lambda *_a: None, is_live=lambda _r: False, processes_inside=lambda _p: ([], 0),
            layout=self.b.layout, places=self.b.settings, list_batch_records=lambda: [self.b.batch],
            copies=self.b.copies)

    def tearDown(self):
        self.b.restore_env()
        shutil.rmtree(self.tmp, ignore_errors=True)


class Gates(NewBuildCase):
    def test_gate_compares_frames_with_working_copy(self):
        folder = wg.resolve_folder(self.b.folder, self.deps)
        self.assertEqual(folder.shelf_path, self.b.working)
        self.assertEqual(folder.batch_id, pf.BATCH_ID)
        ok, line = wg.check_frames(folder, self.deps)
        self.assertTrue(ok)
        self.assertIn(f"{self.b.working}/frames", self.asked)
        self.assertIn("match the working copy", line)
        self.assertNotIn("Shelf", line)

    def test_place_check_names_the_working_copy(self):
        result = wg.run_checks(self.b.folder, self.deps)
        key, ok, line = result.results[0]
        self.assertEqual((key, ok), ("place", True))
        self.assertIn(f"working copy {self.b.working}", line)

    def test_frame_missing_on_working_copy_fails(self):
        self.deps.nas_listing = lambda path: self.asked.append(path) or {}
        folder = wg.resolve_folder(self.b.folder, self.deps)
        with self.assertRaises(wg.CheckFailed) as caught:
            wg.check_frames(folder, self.deps)
        self.assertIn("missing on the working copy", str(caught.exception))

    def test_no_index_line_fails_the_place_check(self):
        self.deps.copies = []
        with self.assertRaises(wg.CheckFailed) as caught:
            wg.resolve_folder(self.b.folder, self.deps)
        self.assertIn("copies index", str(caught.exception))

    def test_wrong_record_fails_the_place_check(self):
        self.b.turn["X"] = os.path.join(self.tmp, "elsewhere", "SCP_T2")
        with self.assertRaises(wg.CheckFailed):
            wg.resolve_folder(self.b.folder, self.deps)

    def test_running_and_unfinished_refused(self):
        self.deps.running_batch = pf.BATCH_ID
        with self.assertRaises(wg.CheckFailed):
            wg.resolve_folder(self.b.folder, self.deps)
        self.deps.running_batch = ""
        self.b.turn["status"] = "running"
        with self.assertRaises(wg.CheckFailed) as caught:
            wg.resolve_folder(self.b.folder, self.deps)
        self.assertIn("not done", str(caught.exception))

    def test_unreadable_settings_refuse(self):
        self.deps.places = None
        self.deps.places_error = "file is broken"
        with self.assertRaises(wg.CheckFailed) as caught:
            wg.resolve_folder(self.b.folder, self.deps)
        self.assertIn("could not be read (file is broken)", str(caught.exception))

    def test_old_build_is_still_placed_by_the_workbench_shape(self):
        old = os.path.join(self.deps.workbench_root, "batch_20261101-010101", "turn001", "MRS_T1_3D")
        os.makedirs(old)
        Path(old, "MRS_T1_2024_2024.psx").write_text("x", encoding="utf-8")
        record = {"batch_id": "batch_20261101-010101", "lane": "voyager1", "status": "done",
                  "turns": [{"id": 1, "status": "done", "shelf": {"MRS_T1_3D": "/volume90/OLD_SHELF_TEST/x/MRS_T1_3D"},
                             "deposit_set": [{"processing_location": old, "readable_ids": ["MRS_T1_2024ann"]}]}]}
        self.deps.load_batch = lambda _bid: record
        folder = wg.resolve_folder(old, self.deps)
        self.assertEqual(folder.shelf_path, "/volume90/OLD_SHELF_TEST/x/MRS_T1_3D")
        self.assertEqual(folder.copy_words, "the Shelf")


class ListBatchesNewPlaces(NewBuildCase):
    def old_batch(self):
        """One old batch with a transect folder under the Workbench, its record readable."""
        folder = os.path.join(self.deps.workbench_root, "batch_20260901-000000", "turn001", "BPT_T1_3D")
        os.makedirs(folder)
        Path(folder, "x").write_bytes(b"12")
        old = {"batch_id": "batch_20260901-000000", "status": "done", "turns": [{"id": 1, "status": "done"}]}
        self.deps.load_batch = lambda bid: old if bid == old["batch_id"] else self.b.batch
        return folder

    def test_list_batches_lists_new_places_marked_by_place(self):
        old_folder = self.old_batch()
        out = wg.list_batches(self.deps)
        self.assertEqual([b["batch_id"] for b in out], [pf.BATCH_ID, "batch_20260901-000000"])
        new, old = out
        stage = self.b.layout.local_stage_folder(self.b.settings, "voyager1").path
        self.assertEqual(new["place"], wg.NEW_PLACE_WORDS.format(stage=stage))
        self.assertIn("new places", new["place"])
        self.assertEqual(new["layout_version"], 2)
        folder = new["turns"][0]["folders"][0]
        self.assertEqual(folder["path"], self.b.folder)
        self.assertEqual(folder["working_copy"], self.b.working)
        self.assertEqual(folder["readable_ids"], list(pf.IDS))
        self.assertIn("old places", old["place"])
        self.assertEqual(old["turns"][0]["folders"][0]["path"], old_folder)

    def test_new_batch_with_no_folder_on_disk_is_left_out(self):
        shutil.rmtree(self.b.folder)
        self.assertEqual(wg.list_batches(self.deps), [])

    def test_new_batch_not_listed_without_places_settings(self):
        self.deps.places = None
        self.assertEqual(wg.list_batches(self.deps), [])

    def test_new_batch_without_working_copy_line_lists_none(self):
        self.deps.copies = []
        folder = wg.list_batches(self.deps)[0]["turns"][0]["folders"][0]
        self.assertEqual(folder["working_copy"], "")

    def test_old_batches_listed_exactly_as_before_plus_their_place(self):
        self.old_batch()
        self.deps.list_batch_records = None
        out = wg.list_batches(self.deps)
        self.assertEqual([b["batch_id"] for b in out], ["batch_20260901-000000"])
        self.assertEqual(sorted(out[0]), ["batch_id", "place", "run_id", "running", "status", "turns"])


class BatchRecords(unittest.TestCase):
    def test_unreadable_record_comes_back_named_and_others_read(self):
        runs = tempfile.mkdtemp(prefix="vt-gn-runs-")
        try:
            for name, text in (("batch_20261225-080012", '{"batch_id": "batch_20261225-080012", "turns": []}'),
                               ("batch_20261225-090000", "{not json"), ("batch_20261225-100000", "[1, 2]")):
                os.makedirs(os.path.join(runs, name))
                Path(runs, name, "batch.json").write_text(text, encoding="utf-8")
            os.makedirs(os.path.join(runs, "other"))
            records, unreadable = cw.split_batch_records(wg.load_batch_records(Path(runs)))
            self.assertEqual(records, [{"batch_id": "batch_20261225-080012", "turns": []}])
            self.assertEqual([name for name, _why in unreadable],
                             [os.path.join(runs, "batch_20261225-090000", "batch.json"),
                              os.path.join(runs, "batch_20261225-100000", "batch.json")])
        finally:
            shutil.rmtree(runs, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
