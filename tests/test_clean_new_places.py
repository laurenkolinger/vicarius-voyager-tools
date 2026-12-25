#!/usr/bin/env python3
"""
Module: tests/test_clean_new_places.py
Purpose: The Workbench cleaner on the new places: a Voyager 1 build of a
         batch whose record says layout_version 2 is found by the folder the
         path library gives it and compared with the working copy the copies
         index gives it; a folder is removed only when it is exactly that
         folder. Adversarial cases: a wrong record, another batch of the same
         minute and name, '..', a link at each level, another file system, an
         edit bench, the move tool's folder, unreadable places settings. The
         old places read exactly as before.
Inputs:  made-up places and folders in a temporary folder (tests/places_fixture.py).
Outputs: unittest results; every temporary folder is removed in tearDown.

Run from the clone root:
    /usr/bin/python3 -m unittest tests.test_clean_new_places -v
"""
from __future__ import annotations

import copy
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from voyagertools import clean_workbench as cw  # noqa: E402
import places_fixture as pf  # noqa: E402

HOST = "storage-host"
# A made-up Shelf folder outside every store tree of the fixture, standing for the old places.
OLD_SHELF = "/volume90/OLD_SHELF_TEST/driver_deposits"


def snap(**entries):
    """A snapshot from name=size pairs."""
    return {name.replace("__", "/"): {"kind": "f", "size": size} for name, size in entries.items()}


def not_live(_row):
    return False


class Base(unittest.TestCase):
    """A made-up build on the new places in a temporary folder."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vt-np-")
        self.b = pf.NewBuild(self.tmp)
        self.removed = []
        self.same = snap(frames__f1=10)

    def tearDown(self):
        self.b.restore_env()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def plan(self, batches=None, copies=None, remote=None, settings="given"):
        settings = self.b.settings if settings == "given" else settings
        return cw.plan_new_builds(self.b.layout, settings, batches or [self.b.batch],
                                  self.b.copies if copies is None else copies, lambda _p: self.same,
                                  remote or (lambda _p: self.same), not_live, places_error="file is broken")

    def delete(self, path=None, batches=None):
        return cw.delete_new_build(path or self.b.folder, self.b.layout, self.b.settings, batches or [self.b.batch],
                                   self.b.copies, lambda _p: self.same, lambda _p: self.same, not_live,
                                   self.removed.append)


class Matching(Base):
    def test_clean_matches_new_folder_by_index(self):
        seen = []
        result = cw.plan_new_builds(self.b.layout, self.b.settings, [self.b.batch], self.b.copies,
                                    lambda p: self.same, lambda p: seen.append(p) or self.same, not_live)
        [folder] = result["folders"]
        self.assertEqual(folder["path"], self.b.folder)
        self.assertEqual(folder["working_copy"], self.b.working)
        self.assertEqual(seen, [self.b.working])
        self.assertTrue(folder["deletable"])
        self.assertEqual(folder["status"], cw.STATUS_IDENTICAL)
        self.assertEqual(folder["readable_ids"], list(pf.IDS))
        out = self.delete()
        self.assertEqual(self.removed, [self.b.folder])
        self.assertEqual(out["working_copy"], self.b.working)

    def test_differs_is_kept(self):
        [folder] = self.plan(remote=lambda _p: snap(frames__f1=11))["folders"]
        self.assertFalse(folder["deletable"])
        self.assertEqual(folder["status"], cw.STATUS_DIFFERS)

    def test_folder_not_on_disk_is_not_listed(self):
        shutil.rmtree(self.b.folder)
        self.assertEqual(self.plan()["folders"], [])

    def test_no_index_line_refuses(self):
        [folder] = self.plan(copies=[])["folders"]
        self.assertEqual(folder["status"], cw.STATUS_NO_WORKING_COPY)
        self.assertIn("0 current working copy lines", folder["detail"])
        self.assertIn(self.b.working, folder["detail"])
        with self.assertRaises(cw.NewPlacesRefused):
            cw.delete_new_build(self.b.folder, self.b.layout, self.b.settings, [self.b.batch], [],
                                lambda _p: self.same, lambda _p: self.same, not_live, self.removed.append)
        self.assertEqual(self.removed, [])

    def test_index_line_not_matched_refuses(self):
        line = dict(self.b.line, check_state="mismatch")
        [folder] = self.plan(copies=[line])["folders"]
        self.assertFalse(folder["deletable"])
        self.assertIn("not matched", folder["detail"])

    def test_two_index_lines_refuse(self):
        [folder] = self.plan(copies=[self.b.line, dict(self.b.line, copy_id="C-2")])["folders"]
        self.assertIn("2 current working copy lines", folder["detail"])

    def test_old_batch_never_planned_here(self):
        old = dict(self.b.batch)
        old.pop("layout_version")
        self.assertEqual(self.plan(batches=[old])["folders"], [])


class WrongRecord(Base):
    def test_wrong_record_folder_refused_naming_both(self):
        self.b.turn["X"] = os.path.join(self.tmp, "elsewhere", "SCP_T2")
        [folder] = self.plan()["folders"]
        self.assertEqual(folder["status"], cw.STATUS_REFUSED)
        self.assertIn(self.b.turn["X"], folder["detail"])
        self.assertIn(os.path.dirname(self.b.folder), folder["detail"])
        with self.assertRaises(cw.NewPlacesRefused):
            self.delete()
        self.assertEqual(self.removed, [])

    def test_batch_folder_not_the_drivers_name_refused(self):
        self.b.batch["batch_folder"] = self.b.batch_folder.replace("_LO", "_MG")
        [folder] = self.plan()["folders"]
        self.assertEqual(folder["status"], cw.STATUS_REFUSED)
        self.assertIn("the driver names it", folder["detail"])

    def test_deposit_not_the_index_folder_refused(self):
        self.b.turn["shelf"] = {"SCP_T2_3D": self.b.working + "_other"}
        [folder] = self.plan()["folders"]
        self.assertFalse(folder["deletable"])
        self.assertIn(self.b.working + "_other", folder["detail"])
        self.assertIn(self.b.working, folder["detail"])

    def test_hand_edited_layout_reported_not_guessed(self):
        self.b.batch["layout_version"] = "2"
        result = self.plan()
        [folder] = result["folders"]
        self.assertEqual((folder["path"], folder["status"], folder["deletable"]),
                         (self.b.folder, cw.STATUS_UNREADABLE, False))
        self.assertIn("layout_version '2'", result["problems"][0])

    def test_other_path_than_the_builds_refused_naming_both(self):
        other = os.path.join(os.path.dirname(self.b.folder), "MRS_T1_3D")
        os.makedirs(other)
        with self.assertRaises(cw.NewPlacesRefused) as caught:
            cw.anchored_new_build(other, self.b.layout, self.b.settings, self.b.batch, self.b.turn)
        self.assertIn(other, str(caught.exception))
        self.assertIn(self.b.folder, str(caught.exception))


class SameMinute(Base):
    def test_another_batch_of_the_same_minute_and_name_refused(self):
        twin = copy.deepcopy(self.b.batch)
        twin["batch_id"] = "batch_20261225-080040"
        [folder, twin_folder] = self.plan(batches=[self.b.batch, twin])["folders"]
        for found in (folder, twin_folder):
            self.assertEqual(found["status"], cw.STATUS_REFUSED)
            self.assertIn("is also the folder of batch", found["detail"])
        with self.assertRaises(cw.NewPlacesRefused):
            self.delete(batches=[self.b.batch, twin])
        self.assertEqual(self.removed, [])


class Paths(Base):
    def test_dot_dot_refused(self):
        sneaky = os.path.join(self.b.folder, "frames", "..")
        with self.assertRaises(cw.NewPlacesRefused) as caught:
            self.delete(path=sneaky)
        self.assertIn("'..'", str(caught.exception))
        self.assertEqual(self.removed, [])

    def test_relative_and_nul_refused(self):
        for bad in ("SCP_T2_3D", self.b.folder + "\0"):
            with self.assertRaises(cw.NewPlacesRefused):
                self.delete(path=bad)
        with self.assertRaises(TypeError):
            self.delete(path=42)

    def test_a_link_at_each_level_refused(self):
        levels = []
        current = self.b.folder
        while current != self.b.top:
            levels.append(current)
            current = os.path.dirname(current)
        levels.append(self.b.top)
        for level in levels:
            with self.subTest(level=level):
                real = level + ".real"
                os.rename(level, real)
                os.symlink(real, level)
                try:
                    with self.assertRaises(cw.NewPlacesRefused) as caught:
                        cw.anchored_new_build(self.b.folder, self.b.layout, self.b.settings, self.b.batch,
                                              self.b.turn)
                    self.assertIn(f"{level} is a link", str(caught.exception))
                    [folder] = self.plan()["folders"]
                    self.assertFalse(folder["deletable"])
                finally:
                    os.unlink(level)
                    os.rename(real, level)
        self.assertEqual(self.removed, [])

    def test_another_file_system_refused(self):
        real_device = cw._device_of

        def device(path):
            return real_device(path) + (1 if path == self.b.folder else 0)

        with mock.patch.object(cw, "_device_of", side_effect=device):
            with self.assertRaises(cw.NewPlacesRefused) as caught:
                self.delete()
        self.assertIn("another file system", str(caught.exception))
        self.assertEqual(self.removed, [])

    def test_a_mount_point_inside_refused(self):
        real_device = cw._device_of
        inner = os.path.join(self.b.folder, "frames")

        def device(path):
            return real_device(path) + (1 if path == inner else 0)

        with mock.patch.object(cw, "_device_of", side_effect=device):
            with self.assertRaises(cw.NewPlacesRefused) as caught:
                self.delete()
        self.assertIn(inner, str(caught.exception))
        self.assertEqual(self.removed, [])


class Fences(Base):
    def test_edit_bench_refused(self):
        bench = self.b.layout.local_stage_folder(self.b.settings, "manual_edit", "ME-20261225-080000-LO").path
        self.b.turn["X"] = bench
        with mock.patch.object(cw, "build_folder", return_value=os.path.join(bench, "SCP_T2_3D")):
            os.makedirs(os.path.join(bench, "SCP_T2_3D"))
            with self.assertRaises(cw.NewPlacesRefused) as caught:
                cw.anchored_new_build(os.path.join(bench, "SCP_T2_3D"), self.b.layout, self.b.settings,
                                      self.b.batch, self.b.turn)
        self.assertIn("manual edit bench", str(caught.exception))

    def test_move_tool_folder_refused(self):
        move = os.path.join(self.b.top, cw.MOVE_TOOL_WORKDIR, "SCP_T2", "SCP_T2_3D")
        os.makedirs(move)
        with mock.patch.object(cw, "build_folder", return_value=move):
            with self.assertRaises(cw.NewPlacesRefused) as caught:
                cw.anchored_new_build(move, self.b.layout, self.b.settings, self.b.batch, self.b.turn)
        self.assertIn("the move tool's work folder", str(caught.exception))

    def test_stage_and_place_roots_refused(self):
        for root in (self.b.top, self.b.layout.local_stage_folder(self.b.settings, "voyager1").path):
            with self.subTest(root=root):
                with mock.patch.object(cw, "build_folder", return_value=root):
                    with self.assertRaises(cw.NewPlacesRefused) as caught:
                        cw.anchored_new_build(root, self.b.layout, self.b.settings, self.b.batch, self.b.turn)
                self.assertIn("place or stage folder itself", str(caught.exception))

    def test_unreadable_settings_refuse_never_fall_back(self):
        result = self.plan(settings=None)
        [folder] = result["folders"]
        self.assertEqual(folder["status"], cw.STATUS_REFUSED)
        self.assertIn("could not be read (file is broken)", folder["detail"])
        self.assertFalse(folder["deletable"])
        with self.assertRaises(cw.NewPlacesRefused):
            cw.delete_new_build(self.b.folder, self.b.layout, None, [self.b.batch], self.b.copies,
                                lambda _p: self.same, lambda _p: self.same, not_live, self.removed.append)
        self.assertEqual(self.removed, [])
        self.assertTrue(os.path.isdir(self.b.folder))

    def test_live_folder_not_deletable(self):
        result = cw.plan_new_builds(self.b.layout, self.b.settings, [self.b.batch], self.b.copies,
                                    lambda _p: self.same, lambda _p: self.same, lambda _row: True)
        self.assertEqual(result["folders"][0]["status"], cw.STATUS_LIVE)


class OldPlaces(unittest.TestCase):
    """A build made before the switch reads exactly as before."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="vt-np-old-")
        self.folder = os.path.join(self.root, "batch_20261101-010101", "turn001", "MRS_T1_3D")
        os.makedirs(self.folder)
        self.shelf = OLD_SHELF + "/run1/MRS_T1_3D"
        self.rows = [{"readable_id": "MRS_T1_2024ann", "processing_location": f"{HOST}:{self.shelf}"}]
        self.same = snap(a=1)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_old_folder_matching_unchanged(self):
        before = cw.plan([self.root], self.rows, lambda _p: self.same, lambda _p: self.same, not_live)
        tmp = tempfile.mkdtemp(prefix="vt-np-fx-")
        build = pf.NewBuild(tmp, make_folder=False)
        try:
            test = cw.store_path_test(build.layout, build.settings)
            after = cw.plan([self.root], self.rows, lambda _p: self.same, lambda _p: self.same, not_live,
                            is_new_store=test)
        finally:
            build.restore_env()
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(before, after)
        [folder] = after["folders"]
        self.assertEqual((folder["status"], folder["shelf_path"], folder["deletable"]),
                         (cw.STATUS_IDENTICAL, self.shelf, True))

    def test_old_folder_never_compared_with_a_new_build_of_its_transect(self):
        tmp = tempfile.mkdtemp(prefix="vt-np-fx-")
        build = pf.NewBuild(tmp, make_folder=False)
        try:
            rows = [{"readable_id": "MRS_T1_2025ann",
                     "processing_location": f"{HOST}:{build.layout.working_project_folder(build.place, 'MRS_T1').path}"}]
            result = cw.plan([self.root], rows, lambda _p: self.same, lambda _p: self.same, not_live,
                             is_new_store=cw.store_path_test(build.layout, build.settings))
        finally:
            build.restore_env()
            shutil.rmtree(tmp, ignore_errors=True)
        [folder] = result["folders"]
        self.assertFalse(folder["deletable"])
        self.assertEqual(folder["status"], cw.STATUS_NOT_SHELVED)
        self.assertIn("working store of the new places", folder["detail"])

    def test_unsafe_location_reads_as_not_the_shelf(self):
        tmp = tempfile.mkdtemp(prefix="vt-np-fx-")
        build = pf.NewBuild(tmp, make_folder=False)
        try:
            self.assertTrue(cw.store_path_test(build.layout, build.settings)(build.place.root + "/../x"))
            self.assertIsNone(cw.store_path_test(build.layout, build.settings)(""))
        finally:
            build.restore_env()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
