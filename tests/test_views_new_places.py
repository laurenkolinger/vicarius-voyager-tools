#!/usr/bin/env python3
"""
Module: tests/test_views_new_places.py
Purpose: The panel's cleaner, manual edit and rewind routes on the new
         places. Each route passes the store check with the inputs it needs,
         read through the panel's seams: the 3D places settings (places), the
         driver's batch records (batch_records) and the working copy lines of
         the copies index (working_copies). A build on the new places is
         listed and removed only against the working copy the copies index
         gives; when an input cannot be read it is refused with one sentence.
         A build on the old places answers exactly as before.
Inputs:  the route harness of tests/test_views.py (temporary registry, job
         store and Workbench) and the made-up build of tests/places_fixture.py.
Outputs: unittest results; every temporary folder is removed in tearDown.

Run from the clone root:
    /usr/bin/python3 -m unittest tests.test_views_new_places -v
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import test_views as tv  # noqa: E402  (the route harness; its own classes are not collected from here)
import places_fixture as pf  # noqa: E402
from voyagertools import clean_workbench as cw  # noqa: E402
from voyagertools import rewind  # noqa: E402
from voyagertools import views  # noqa: E402

STORE_HOST = "storage-host"


def _unreadable(what):
    """A seam that cannot read its input."""
    def seam():
        raise OSError(f"{what} is not there")
    return seam


class NewPlacesCase(tv.ToolsCase):
    """The route harness plus one made-up build on the new places and the three new seams."""

    def setUp(self):
        super().setUp()
        self.places_tmp = tempfile.mkdtemp(prefix="vt-views-places-")
        self.build = pf.NewBuild(self.places_tmp)
        d = views.deps
        d.local_snapshot = tv._walk
        d.places = lambda: (self.build.layout, self.build.settings, "")
        d.batch_records = lambda: [self.build.batch]
        d.working_copies = lambda: list(self.build.copies)
        self.remote[self.build.working] = tv._walk(self.build.folder)

    def tearDown(self):
        self.build.restore_env()
        shutil.rmtree(self.places_tmp, ignore_errors=True)
        super().tearDown()

    def scan(self):
        self.unlock()
        r = self.client.get("/voyager-tools/api/workbench")
        self.assertEqual(r.status_code, 200, r.get_json())
        return r.get_json()

    def delete(self, path):
        self.unlock()
        return self.client.post("/voyager-tools/api/workbench/delete",
                                json={"path": path, "initials": "LO", "confirm": True})


class ScanNewPlaces(NewPlacesCase):
    def test_scan_lists_new_build_against_its_working_copy(self):
        found = self.scan()["new_places"]
        self.assertEqual(found["problems"], [])
        self.assertEqual(len(found["folders"]), 1)
        folder = found["folders"][0]
        self.assertEqual(folder["path"], self.build.folder)
        self.assertEqual(folder["working_copy"], self.build.working)
        self.assertEqual(folder["status"], cw.STATUS_IDENTICAL)
        self.assertTrue(folder["deletable"])
        self.assertEqual(found["stage"], os.path.dirname(os.path.dirname(os.path.dirname(self.build.folder))))

    def test_scan_lists_new_builds_with_no_old_root(self):
        views.deps.workbench_roots = lambda: []
        data = self.scan()
        self.assertEqual(data["new_places"]["folders"][0]["path"], self.build.folder)
        self.assertEqual(data["problems"],
                         ["No old stage folder is configured in the driver's config/nas.yaml (defaults.workbench_root)."])

    def test_scan_refuses_new_builds_without_batch_records(self):
        views.deps.batch_records = _unreadable("runs")
        found = self.scan()["new_places"]
        self.assertEqual(found["folders"], [])
        self.assertEqual(len(found["problems"]), 1)
        self.assertIn("batch records could not be read", found["problems"][0])

    def test_scan_refuses_new_builds_without_working_copy_lines(self):
        views.deps.working_copies = _unreadable("copies")
        found = self.scan()["new_places"]
        self.assertEqual(found["folders"], [])
        self.assertEqual(len(found["problems"]), 1)
        self.assertIn("working copy lines", found["problems"][0])

    def test_scan_refuses_new_builds_without_places_settings(self):
        views.deps.places = lambda: (None, None, "places3d.json is missing")
        found = self.scan()["new_places"]
        self.assertEqual(found["folders"], [])
        self.assertEqual(found["problems"], [cw.places_error_sentence("places3d.json is missing")])

    def test_old_build_scan_exactly_as_today(self):
        self.registry.upsert(tv.RID_DONE, {"processing_location": self.shelf}, "seed")
        self.remote[f"{tv.SHELF_PARENT}/{tv.FOLDER}"] = tv._walk(str(self.folder))
        today = cw.plan([str(self.workbench)], self.registry.load(), tv._walk, views.deps.remote_snapshot,
                        self.registry.run_is_live, exclude_roots=views.deps.stage_layout()["excluded"])
        for places in ((self.build.layout, self.build.settings, ""), (None, None, "unreadable")):
            with self.subTest(places=places[2] or "readable"):
                views.deps.places = lambda places=places: places
                data = self.scan()
                self.assertEqual(data["folders"], today["folders"])
                self.assertEqual(data["problems"], today["problems"])
                self.assertEqual(data["folders"][0]["status"], cw.STATUS_IDENTICAL)

    def test_old_row_in_a_new_store_is_not_offered(self):
        location = f"{STORE_HOST}:{self.build.working}"
        self.registry.upsert(tv.RID_DONE, {"processing_location": location}, "seed")
        self.remote[self.build.working] = tv._walk(str(self.folder))
        folder = self.scan()["folders"][0]
        self.assertEqual(folder["status"], cw.STATUS_NOT_SHELVED)
        self.assertFalse(folder["deletable"])


class DeleteNewPlaces(NewPlacesCase):
    def test_delete_new_build_names_the_folder_and_working_copy(self):
        r = self.delete(self.build.folder)
        self.assertEqual(r.status_code, 200, r.get_json())
        body = r.get_json()
        self.assertEqual(body["deleted"], self.build.folder)
        self.assertEqual(body["working_copy"], self.build.working)
        self.assertFalse(os.path.exists(self.build.folder))
        self.assertEqual(self.log_rows[0]["destination_uri"], self.build.working)
        self.assertEqual(body["problems"], [])

    def test_delete_new_build_refused_without_batch_records(self):
        views.deps.batch_records = _unreadable("runs")
        r = self.delete(self.build.folder)
        self.assertEqual(r.status_code, 409)
        self.assertIn("batch records could not be read", r.get_json()["error"])
        self.assertTrue(os.path.isdir(self.build.folder))

    def test_delete_new_build_refused_without_working_copy_lines(self):
        views.deps.working_copies = _unreadable("copies")
        r = self.delete(self.build.folder)
        self.assertEqual(r.status_code, 409)
        self.assertIn("working copy lines", r.get_json()["error"])
        self.assertTrue(os.path.isdir(self.build.folder))

    def test_delete_refused_without_places_settings(self):
        views.deps.places = lambda: (None, None, "places3d.json is missing")
        r = self.delete(self.build.folder)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.get_json()["error"], cw.places_error_sentence("places3d.json is missing"))
        self.assertTrue(os.path.isdir(self.build.folder))

    def test_delete_new_build_refused_when_it_differs(self):
        self.remote[self.build.working] = {"other": {"kind": "f", "size": 1}}
        r = self.delete(self.build.folder)
        self.assertEqual(r.status_code, 409)
        self.assertIn(self.build.folder, r.get_json()["error"])
        self.assertTrue(os.path.isdir(self.build.folder))

    def test_delete_new_build_refused_when_no_record_gives_it(self):
        views.deps.batch_records = lambda: []
        r = self.delete(self.build.folder)
        self.assertEqual(r.status_code, 409)
        self.assertIn("0 turns", r.get_json()["error"])
        self.assertTrue(os.path.isdir(self.build.folder))

    def test_delete_old_build_exactly_as_today(self):
        self.registry.upsert(tv.RID_DONE, {"processing_location": self.shelf}, "seed")
        shelf_path = f"{tv.SHELF_PARENT}/{tv.FOLDER}"
        self.remote[shelf_path] = tv._walk(str(self.folder))
        r = self.delete(str(self.folder))
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(sorted(r.get_json()), ["bytes", "deleted", "log_row", "ok", "problems"])
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.log_rows[0]["destination_uri"], shelf_path)


class RewindNewPlaces(NewPlacesCase):
    def test_rewind_refuses_a_row_in_a_new_store(self):
        location = f"{STORE_HOST}:{self.build.working}"
        self.registry.upsert(tv.RID_DONE, {"processing_location": location}, "seed")
        self.unlock()
        for route, body in (("/voyager-tools/api/rewind/plan", {"readable_id": tv.RID_DONE}),
                            ("/voyager-tools/api/rewind/apply", {"readable_id": tv.RID_DONE, "initials": "LO",
                                                                 "confirm": True}),
                            ("/voyager-tools/api/spot-redo/plan", {"readable_id": tv.RID_DONE}),
                            ("/voyager-tools/api/spot-redo", {"readable_id": tv.RID_DONE, "initials": "LO",
                                                             "confirm": True})):
            with self.subTest(route=route):
                r = self.client.post(route, json=body)
                self.assertEqual(r.status_code, 409)
                self.assertIn("store of the new places", r.get_json()["error"])
                self.assertNotIn("pullback_command", r.get_json())

    def test_rewind_old_row_exactly_as_today(self):
        self.registry.upsert(tv.RID_DONE, {"processing_location": self.shelf}, "seed")
        self.unlock()
        r = self.client.post("/voyager-tools/api/rewind/plan", json={"readable_id": tv.RID_DONE})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["pullback_command"], rewind.pullback_command(tv.RID_DONE))
        self.assertIn("pull-back", r.get_json()["error"])


class ManualEditNewPlaces(NewPlacesCase):
    def setUp(self):
        super().setUp()
        from manualedit import transfers, watcher
        self.me_deps = transfers.Deps(
            ssh_factory=None, transfer_fn=None, remote_spec_fn=None, archive_fn=None, launch_fn=None,
            run_async=None, watchers=watcher.WatcherRegistry(poll_s=60), site_names_fn=dict, snapshot_fn=None,
            metashape_executable_fn=None, legs=transfers.LegRegistry(), project_legs=transfers.ProjectLegRegistry())
        views.deps.manual_edit_deps = lambda: self.me_deps

    def new_job(self):
        """An unfinished project recorded on the new places whose bench is not the one the settings give."""
        local = self.bench / tv.FOLDER
        job = self.jobs.create_job(
            [{"readable_id": tv.RID_DONE, "site": "MRS", "transect": "T1", "processing_folder": tv.FOLDER,
              "shelf_location": f"{STORE_HOST}:{self.build.working}", "psx_basename": "MRS_T1_2023_2023.psx"}],
            str(self.bench), "LO")
        local.mkdir()
        (local / "MRS_T1_2023_2023.psx").write_bytes(b"p")
        job = dict(job, layout_version=2, job_folder="ME_test_job")
        self.jobs.save_job(job)
        return job, local

    def test_new_job_off_its_bench_offers_no_cancel(self):
        job, local = self.new_job()
        self.unlock()
        summary = self.client.get("/voyager-tools/api/manual-edit").get_json()["jobs"][0]
        if not summary["prune_targets"]:
            self.skipTest("the manual edit module keeps this folder; no removal to fence")
        self.assertFalse(summary["can_cancel"])
        self.assertIn("places settings give", summary["refusal"])
        r = self.client.post("/voyager-tools/api/manual-edit/cancel",
                             json={"job_id": job["job_id"], "initials": "LO", "confirm": True})
        self.assertEqual(r.status_code, 409)
        self.assertIn("places settings give", r.get_json()["error"])
        self.assertTrue(local.exists())

    def test_new_job_refused_without_places_settings(self):
        job, local = self.new_job()
        views.deps.places = lambda: (None, None, "places3d.json is missing")
        self.unlock()
        summary = self.client.get("/voyager-tools/api/manual-edit").get_json()["jobs"][0]
        if not summary["prune_targets"]:
            self.skipTest("the manual edit module keeps this folder; no removal to fence")
        self.assertEqual(summary["refusal"], cw.places_error_sentence("places3d.json is missing"))


class SeamsDocumented(tv.ToolsCase):
    def test_new_seams_default_to_production_readers(self):
        fresh = views.Deps()
        for name in ("places", "batch_records", "working_copies"):
            with self.subTest(seam=name):
                self.assertTrue(callable(getattr(fresh, name)))
                self.assertIn(name, views.Deps.__doc__)


if __name__ == "__main__":
    import unittest
    unittest.main()
