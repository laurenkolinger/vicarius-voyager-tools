#!/usr/bin/env python3
"""
Module: tests/test_stage_and_bench_new_places.py
Purpose: The Voyager 2 stage cleaner never judges an old stage copy by the
         rows of a build on the new places, and the manual edit cleaner's
         bench fence holds every folder the prune would remove to the one
         bench the path library gives a project on the new places. Both read
         exactly as before for a build or project on the old places.
Inputs:  made-up places and folders in a temporary folder (tests/places_fixture.py).
Outputs: unittest results; every temporary folder is removed in tearDown.

Run from the clone root:
    /usr/bin/python3 -m unittest tests.test_stage_and_bench_new_places -v
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from voyagertools import clean_manual_edit as cme  # noqa: E402
from voyagertools import clean_voyager2_stage as cvs  # noqa: E402
from voyagertools import clean_workbench as cw  # noqa: E402
import places_fixture as pf  # noqa: E402

HOST = "storage-host"
# A made-up Shelf folder outside every store tree of the fixture, standing for the old places.
OLD_SHELF = "/volume90/OLD_SHELF_TEST/driver_deposits"
JOB_FOLDER = "20261225-0900_SCP_T2_2023ann_to_2024_pbl_LO"


def no_facts(_rid):
    return {}


def not_live(_row):
    return False


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vt-sb-")
        self.b = pf.NewBuild(self.tmp, make_folder=False)
        self.test = cw.store_path_test(self.b.layout, self.b.settings)

    def tearDown(self):
        self.b.restore_env()
        shutil.rmtree(self.tmp, ignore_errors=True)


class Voyager2Stage(Fixture):
    def setUp(self):
        super().setUp()
        self.stage = os.path.join(self.tmp, "old_stage")
        self.copy = os.path.join(self.stage, "batch_v2_20261101-010101", "turn001", "SCP_T2_3D")
        os.makedirs(self.copy)
        shelf = OLD_SHELF + "/run9"
        self.old_rows = [{"readable_id": "SCP_T2_2023ann", "step2_status": "complete",
                          "processing_location": f"{HOST}:{shelf}/SCP_T2_3D",
                          "output_location": f"{HOST}:{shelf}/SCP_T2_3doutput",
                          "output_location_verified": "2026-11-02 10:00 AST"}]
        product = self.b.layout.product_folder(pf.fixture_places.fx_place(self.b.settings, "products", 0),
                                               "SCP", "T2", "SCP_T2_2023ann").path
        self.new_rows = [dict(self.old_rows[0], processing_location=f"{HOST}:{self.b.working}",
                              output_location=f"{HOST}:{product}")]

    def plan(self, rows, test):
        return cvs.plan(self.stage, rows, no_facts, lambda _p: {}, lambda _p: {}, not_live, is_new_store=test)

    def test_old_stage_copy_reads_as_before(self):
        before = cvs.plan(self.stage, self.old_rows, no_facts, lambda _p: {}, lambda _p: {}, not_live)
        after = self.plan(self.old_rows, self.test)
        self.assertEqual(before, after)
        self.assertTrue(after["folders"][0]["deletable"])

    def test_old_stage_copy_never_judged_by_a_new_build(self):
        unguarded = self.plan(self.new_rows, None)["folders"][0]
        self.assertTrue(unguarded["deletable"], "without the store test the old reading is unchanged")
        [folder] = self.plan(self.new_rows, self.test)["folders"]
        self.assertFalse(folder["deletable"])
        self.assertEqual(folder["status"], cw.STATUS_NOT_SHELVED)
        self.assertIn("of the new places", folder["detail"])


class BenchFence(Fixture):
    def setUp(self):
        super().setUp()
        self.bench = self.b.layout.local_stage_folder(self.b.settings, "manual_edit", JOB_FOLDER).path
        self.folder = os.path.join(self.bench, "SCP_T2_3D")
        os.makedirs(self.folder)
        self.job = {"job_id": "ME-20261225-090000-LO", "phase": "editing", "layout_version": 2,
                    "job_folder": JOB_FOLDER, "edit_bench": self.bench,
                    "rows": [{"readable_id": "SCP_T2_2023ann", "site": "SCP", "transect": "T2",
                              "local_path": self.folder}]}
        self.plan = [{"folder": "SCP_T2_3D", "local_path": self.folder, "keep": ""}]
        self.fence = cme.bench_fence(self.b.layout, self.b.settings)

    def summary(self, job=None, plan=None, fence="given"):
        return cme.summarise(job or self.job, [], "", plan or self.plan, self.fence if fence == "given" else fence)

    def test_own_bench_folder_may_be_pruned(self):
        out = self.summary()
        self.assertTrue(out["can_cancel"])
        self.assertEqual(out["prune_targets"], ["SCP_T2_3D"])

    def test_old_project_reads_as_before(self):
        old = dict(self.job)
        old.pop("layout_version")
        old["edit_bench"] = os.path.join(self.tmp, "editbench")
        plan = [{"folder": "SCP_T2_3D", "local_path": os.path.join(self.tmp, "anywhere", "SCP_T2_3D"), "keep": ""}]
        self.assertEqual(cme.summarise(old, [], "", plan), cme.summarise(old, [], "", plan, self.fence))

    def test_folder_of_another_project_refused(self):
        other = self.b.layout.local_stage_folder(self.b.settings, "manual_edit", JOB_FOLDER + "X").path
        plan = [{"folder": "SCP_T2_3D", "local_path": os.path.join(other, "SCP_T2_3D"), "keep": ""}]
        out = self.summary(plan=plan)
        self.assertFalse(out["can_cancel"])
        self.assertIn(self.bench, out["refusal"])
        self.assertIn(other, out["refusal"])

    def test_recorded_bench_not_the_settings_bench_refused(self):
        job = dict(self.job, edit_bench=os.path.join(self.tmp, "elsewhere"))
        out = self.summary(job=job)
        self.assertFalse(out["can_cancel"])
        self.assertIn("elsewhere", out["refusal"])
        self.assertIn(self.bench, out["refusal"])

    def test_dot_dot_and_link_refused(self):
        sneaky = [{"folder": "SCP_T2_3D", "local_path": os.path.join(self.folder, "..", "SCP_T2_3D"), "keep": ""}]
        self.assertIn("'..'", self.summary(plan=sneaky)["refusal"])
        real = self.bench + ".real"
        os.rename(self.bench, real)
        os.symlink(real, self.bench)
        try:
            out = self.summary()
            self.assertFalse(out["can_cancel"])
            self.assertIn(f"{self.bench} is a link", out["refusal"])
        finally:
            os.unlink(self.bench)
            os.rename(real, self.bench)

    def test_unreadable_settings_refuse(self):
        out = self.summary(fence=cme.bench_fence(self.b.layout, None, "file is broken"))
        self.assertFalse(out["can_cancel"])
        self.assertIn("could not be read (file is broken)", out["refusal"])

    def test_kept_folders_are_not_fenced(self):
        plan = [{"folder": "SCP_T2_3D", "local_path": "/anywhere/else", "keep": "opened in Metashape"}]
        self.assertTrue(self.summary(plan=plan)["can_cancel"])

    def test_an_earlier_refusal_is_kept(self):
        out = cme.summarise(self.job, [], "The pull is still copying.", self.plan, self.fence)
        self.assertEqual(out["refusal"], "The pull is still copying.")


if __name__ == "__main__":
    unittest.main()
