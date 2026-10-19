#!/usr/bin/env python3
"""
Module: tests/test_workbench_gates.py
Purpose: Unit, adversarial and integration tests for voyagertools.workbench_gates:
         each of the six checks passing and failing, the verdict shape, the
         batch listing, the guarded clear, the record readers and the frame
         checksum wiring.
Inputs:  a fake Workbench, fake driver records and a fake NAS, all built under
         temporary folders; no ssh, no real driver_staging, no NAS.
Outputs: unittest results; every temporary folder is removed in tearDown.

Run from the clone root:
    /usr/bin/python3 -m unittest discover -s tests -v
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
sys.path.insert(0, str(HERE.parent))

from voyagertools import workbench_gates as wg  # noqa: E402

HOST = "10.0.0.5"
BATCH = "batch_20261001-024859"
RUNNING = "batch_20261016-225420"
SHELF = "/volume6/Archive8_12TB/driver_deposits/run1/BPT_T1_3D"
VIDEO_DIR = "/volume5/Archive/2026/site"
VIDEO = f"{VIDEO_DIR}/v1.mp4"
VIDEO_BYTES = 1234
FRAME_STAMP = datetime(2026, 10, 4, 9, 0, tzinfo=wg.AST).timestamp()
NOW = datetime(2026, 10, 19, 12, 0, tzinfo=wg.AST).timestamp()
PSX_SIZE, PSX_MTIME_NS = 5, 1_791_000_000 * 10**9 + 7
FILES = {"a.bin": (10, 1_791_000_001)}


class World:
    """A fake Workbench with one finished transect folder, its driver records and its NAS copy."""

    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix="vt-gates-")
        self.root = os.path.realpath(self.tmp)
        self.wb = os.path.join(self.root, "wb")
        self.folder = os.path.join(self.wb, BATCH, "turn001", "BPT_T1_3D")
        self.now = NOW
        self.live = False
        self.users: list[str] = []
        self.log: list[dict] = []
        self.batches = {BATCH: self.batch_record(), RUNNING: {"batch_id": RUNNING, "status": "running", "turns": []}}
        self.rows = [{"readable_id": "R1", "video_location": f"{HOST}:{VIDEO_DIR}", "original_videos": "v1.mp4",
                      "processing_location": f"{HOST}:{SHELF}", "manual_edit_status": "done"}]
        self.jobs = [self.job_record()]
        self.uploads = [self.upload_record()]
        self.nas = {SHELF: {"BPT_T1.psx": (PSX_SIZE, PSX_MTIME_NS // 10**9)},
                    f"{SHELF}/BPT_T1.files": {**FILES, "lock": (1, 1)}}
        self.sizes = {VIDEO: VIDEO_BYTES}
        self.fresh = None
        self.build_folder()

    # ---- builders ----
    def batch_record(self) -> dict:
        return {"batch_id": BATCH, "status": "done", "run_id": "run_1", "turns": [{
            "id": 1, "status": "done", "shelf": {"BPT_T1_3D": SHELF},
            "deposit_set": [{"processing_location": f"/x/BPT_T1_3D", "readable_ids": ["R1"]}],
            "source_sizes": {VIDEO: VIDEO_BYTES},
            "verify": {"deposit": {"per_folder": {"BPT_T1_3D": {
                "passed": True, "mode": "strict", "checked_at": "2026-10-04 10:00 AST"}}}}}]}

    def job_record(self) -> dict:
        return {"job_id": "ME-1", "created_at": "2026-10-12T10:00:00", "phase": "done", "rows": [],
                "projects": {"BPT_T1.psx": {"state": "done", "uploaded_at": "2026-10-13T09:00:00-04:00",
                                            "uploaded_identity": {"files_count": 1, "files_bytes": 10,
                                                                  "psx_size": PSX_SIZE, "psx_mtime_ns": PSX_MTIME_NS}}}}

    def upload_record(self) -> dict:
        return {"items": [{"job_id": "ME-1", "psx": "BPT_T1.psx", "state": "uploaded", "shelf_path": SHELF,
                           "finished_at": "2026-10-13T09:30:00",
                           "verify": {"passed": True, "mode": "strict", "checked_at": "2026-10-13 09:31 AST"}}]}

    def build_folder(self) -> None:
        os.makedirs(os.path.join(self.folder, "frames"))
        os.makedirs(os.path.join(self.folder, "BPT_T1.files"))
        Path(self.folder, "BPT_T1.psx").write_bytes(b"12345")
        Path(self.folder, "BPT_T1.files", "a.bin").write_bytes(b"0123456789")
        Path(self.folder, ".processing.lock").write_text("pid")
        self.shelf_frames = {}
        for name, body in (("f1.jpg", b"aaaa"), ("f2.jpg", b"bbbbbb")):
            path = os.path.join(self.folder, "frames", name)
            Path(path).write_bytes(body)
            os.utime(path, (FRAME_STAMP, FRAME_STAMP))
            self.shelf_frames[name] = (len(body), int(FRAME_STAMP))
        self.nas[f"{SHELF}/frames"] = self.shelf_frames

    def deps(self, fresh=None) -> wg.Deps:
        def listing(path):
            if path not in self.nas:
                raise OSError(f"no such NAS folder {path}")
            return dict(self.nas[path])

        def load_batch(batch_id):
            if batch_id not in self.batches:
                raise ValueError(f"no record for {batch_id}")
            return copy.deepcopy(self.batches[batch_id])

        return wg.Deps(
            workbench_root=self.wb, excluded_roots={"the Edit bench": os.path.join(self.wb, "editbench")},
            nas_host=HOST, source_roots=["/volume5/Archive"], running_batch=RUNNING, rows=self.rows, jobs=self.jobs,
            uploads=self.uploads, load_batch=load_batch, nas_listing=listing,
            nas_sizes=lambda paths: {p: self.sizes[p] for p in paths if p in self.sizes},
            is_live=lambda _row: self.live, processes_inside=lambda _p: list(self.users),
            fresh_checksum=fresh if fresh is not None else self.fresh, rmtree=shutil.rmtree,
            append_log=self.log.append, clock=lambda: self.now)

    def close(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)

    def verdict(self, **kw):
        return wg.check_folder(kw.pop("path", self.w.folder), self.w.deps(**kw))

    def check(self, verdict, key):
        return next(c for c in verdict["checks"] if c["key"] == key)

    def assertFailsAt(self, verdict, key, text=""):
        self.assertFalse(verdict["passed"])
        item = self.check(verdict, key)
        self.assertIs(item["passed"], False, item)
        self.assertIn(text, item["sentence"])
        later = wg.CHECK_ORDER[wg.CHECK_ORDER.index(key) + 1:]
        for k in later:
            self.assertIs(self.check(verdict, k)["passed"], None)
            self.assertEqual(self.check(verdict, k)["sentence"], f"Not checked: {wg.CHECK_LABELS[key]} did not pass.")


class Contract(Base):
    def test_passing_verdict_shape(self):
        v = self.verdict()
        self.assertTrue(v["passed"], v["checks"])
        self.assertEqual([c["key"] for c in v["checks"]], list(wg.CHECK_ORDER))
        self.assertEqual([c["label"] for c in v["checks"]], [wg.CHECK_LABELS[k] for k in wg.CHECK_ORDER])
        self.assertTrue(all(c["passed"] is True for c in v["checks"]))
        self.assertEqual(v["folder"], "BPT_T1_3D")
        self.assertEqual(v["transect"], "BPT_T1")
        self.assertEqual(v["shelf_path"], SHELF)
        self.assertEqual(v["batch_id"], BATCH)
        self.assertEqual(v["checked_at"], "2026-10-19 12:00:00 AST")
        self.assertEqual(v["checked_at_epoch"], NOW)
        self.assertEqual(len(v["fingerprint"]), 64)
        self.assertEqual(v["bytes"], 5 + 10 + 4 + 6 + 3)
        self.assertEqual(v["path"], self.w.folder)

    def test_constants(self):
        self.assertEqual(wg.CHECK_ORDER, ("place", "in_use", "pointers", "manual_edit", "footage", "frames"))
        self.assertEqual(wg.CHECK_LABELS["frames"], "Frames checksum")
        self.assertEqual(wg.VERDICT_MAX_AGE_S, 21600)

    def test_verdict_is_json_serialisable(self):
        json.dumps(self.verdict())


class Place(Base):
    def test_outside_root(self):
        other = os.path.join(self.w.root, "elsewhere", BATCH, "turn001", "BPT_T1_3D")
        os.makedirs(other)
        self.assertFailsAt(self.verdict(path=other), "place", "not inside a Workbench root")

    def test_edit_bench_path(self):
        bench = os.path.join(self.w.wb, "editbench", BATCH, "turn001", "BPT_T1_3D")
        os.makedirs(bench)
        self.assertFailsAt(self.verdict(path=bench), "place", "the Edit bench")

    def test_symlink_folder(self):
        real = self.w.folder + "_real"
        os.rename(self.w.folder, real)
        os.symlink(real, self.w.folder)
        self.assertFailsAt(self.verdict(), "place", "symlink")

    def test_wrong_shape_and_wrong_types(self):
        for bad in ("relative/BPT_T1_3D", "", self.w.wb, 7, None, "/x\0y"):
            v = wg.check_folder(bad, self.w.deps())
            self.assertFalse(v["passed"], bad)
            self.assertIs(v["checks"][0]["passed"], False)
        shallow = os.path.join(self.w.wb, BATCH, "BPT_T1_3D")
        os.makedirs(shallow)
        self.assertFailsAt(self.verdict(path=shallow), "place", "not a Voyager 1 transect folder")

    def test_missing_folder(self):
        gone = os.path.join(self.w.wb, BATCH, "turn001", "ZZZ_T9_3D")
        self.assertFailsAt(self.verdict(path=gone), "place", "not a directory")

    def test_running_batch_refused(self):
        run_dir = os.path.join(self.w.wb, RUNNING, "turn001", "BPT_T1_3D")
        os.makedirs(run_dir)
        self.assertFailsAt(self.verdict(path=run_dir), "place", "running now")

    def test_turn_not_done(self):
        self.w.batches[BATCH]["turns"][0]["status"] = "running"
        self.assertFailsAt(self.verdict(), "place", "not done")

    def test_no_shelf_copy_recorded(self):
        self.w.batches[BATCH]["turns"][0]["shelf"] = {}
        self.assertFailsAt(self.verdict(), "place", "no Shelf copy")

    def test_two_project_files_or_none(self):
        Path(self.w.folder, "other.psx").write_bytes(b"x")
        self.assertFailsAt(self.verdict(), "place", "2 project files")
        os.remove(os.path.join(self.w.folder, "other.psx"))
        os.remove(os.path.join(self.w.folder, "BPT_T1.psx"))
        self.assertFailsAt(self.verdict(), "place", "0 project files")

    def test_no_timepoints(self):
        self.w.batches[BATCH]["turns"][0]["deposit_set"] = []
        self.assertFailsAt(self.verdict(), "place", "no timepoints")

    def test_malformed_batch_json_gives_a_sentence(self):
        for bad in ([], "text", {"turns": "nope"}, {}):
            self.w.batches[BATCH] = bad
            v = self.verdict()
            self.assertFailsAt(v, "place")
        deps = self.w.deps()
        deps.load_batch = lambda _b: (_ for _ in ()).throw(ValueError("x.json cannot be read: bad json"))
        v = wg.check_folder(self.w.folder, deps)
        self.assertIn("cannot be read", self.check(v, "place")["sentence"])


class InUse(Base):
    def test_live_lock(self):
        self.w.live = True
        self.assertFailsAt(self.verdict(), "in_use", "processing lock")

    def test_process_inside(self):
        self.w.users = ["123 Metashape", "124 python"]
        self.assertFailsAt(self.verdict(), "in_use", "123 Metashape")

    def test_user_list_is_capped_to_five(self):
        self.w.users = [f"{i} p" for i in range(30)]
        self.assertNotIn("10 p", self.check(self.verdict(), "in_use")["sentence"])


class Pointers(Base):
    def test_registry_row_inside(self):
        for column in wg.LOCATION_COLUMNS:
            self.w.rows[0][column] = f"{HOST}:{self.w.folder}/frames"
            self.assertFailsAt(self.verdict(), "pointers", column)
            self.w.rows[0][column] = ""
        self.w.rows[0].update(video_location=f"{HOST}:{VIDEO_DIR}", processing_location=f"{HOST}:{SHELF}")

    def test_plain_local_path_inside(self):
        self.w.rows.append({"readable_id": "R9", "processing_location": self.w.folder})
        self.assertFailsAt(self.verdict(), "pointers", "R9")

    def test_unfinished_job_inside(self):
        self.w.jobs.append({"job_id": "ME-2", "phase": "editing", "rows": [{"local_path": self.w.folder + "/BPT_T1.psx"}]})
        self.assertFailsAt(self.verdict(), "pointers", "ME-2")

    def test_finished_job_inside_is_fine_and_sibling_name_prefix_is_not_inside(self):
        self.w.jobs.append({"job_id": "ME-3", "phase": "done", "rows": [{"local_path": self.w.folder}]})
        self.w.jobs.append({"job_id": "ME-4", "phase": "editing", "rows": [{"local_path": self.w.folder + "_other/x"}]})
        self.assertTrue(self.check(self.verdict(), "pointers")["passed"])

    def test_junk_rows_and_jobs_do_not_crash(self):
        self.w.rows.extend([None, 5, "x", {"readable_id": "R8", "video_location": None}])
        self.w.jobs.extend([None, "x", {"phase": "editing", "rows": [None, 3, {"local_path": None}]}])
        self.assertTrue(self.verdict()["passed"])

    def test_unreadable_job_record_fails_with_sentence(self):
        self.w.jobs.append({wg.UNREADABLE_KEY: "/x/ME-9.json", "error": "bad json"})
        self.assertFailsAt(self.verdict(), "pointers", "/x/ME-9.json")


class ManualEdit(Base):
    def project(self):
        return self.w.jobs[0]["projects"]["BPT_T1.psx"]

    def test_no_job(self):
        self.w.jobs.clear()
        self.assertFailsAt(self.verdict(), "manual_edit", "No manual edit job")

    def test_project_not_uploaded(self):
        self.project()["state"] = "editing"
        self.assertFailsAt(self.verdict(), "manual_edit", "not uploaded")
        self.project().update(state="done", uploaded_at="")
        self.assertFailsAt(self.verdict(), "manual_edit", "not uploaded")

    def test_no_upload_record(self):
        self.w.uploads.clear()
        self.assertFailsAt(self.verdict(), "manual_edit", "No upload")

    def test_upload_still_running(self):
        self.w.uploads[0]["items"][0]["state"] = "uploading"
        self.assertFailsAt(self.verdict(), "manual_edit", "'uploading'")

    def test_upload_interrupted(self):
        self.w.uploads[0]["items"][0]["state"] = "interrupted"
        self.assertFailsAt(self.verdict(), "manual_edit", "'interrupted'")

    def test_upload_verification_not_strict_or_not_passed(self):
        verify = self.w.uploads[0]["items"][0]["verify"]
        verify["mode"] = "quick"
        self.assertFailsAt(self.verdict(), "manual_edit", "checksum check")
        verify.update(mode="strict", passed=False)
        self.assertFailsAt(self.verdict(), "manual_edit", "checksum check")
        self.w.uploads[0]["items"][0]["verify"] = "yes"
        self.assertFailsAt(self.verdict(), "manual_edit", "checksum check")

    def test_upload_went_elsewhere(self):
        self.w.uploads[0]["items"][0]["shelf_path"] = "/volume6/other"
        self.assertFailsAt(self.verdict(), "manual_edit", "went to /volume6/other")

    def test_newest_upload_item_wins(self):
        late = copy.deepcopy(self.w.uploads[0])
        late["items"][0].update(state="interrupted", finished_at="2026-10-16T15:41:25")
        self.w.uploads.append(late)
        self.assertFailsAt(self.verdict(), "manual_edit", "'interrupted'")

    def test_registry_row_not_done_or_not_on_shelf(self):
        self.w.rows[0]["manual_edit_status"] = "pending"
        self.assertFailsAt(self.verdict(), "manual_edit", "R1")
        self.w.rows[0].update(manual_edit_status="done", processing_location=f"{HOST}:/somewhere/else")
        self.assertFailsAt(self.verdict(), "manual_edit", "R1")

    def test_shelf_project_changed_after_upload(self):
        self.w.nas[f"{SHELF}/BPT_T1.files"]["extra.bin"] = (3, 9)
        self.assertFailsAt(self.verdict(), "manual_edit", "changed after its upload")

    def test_shelf_files_resized(self):
        self.w.nas[f"{SHELF}/BPT_T1.files"]["a.bin"] = (11, 1)
        self.assertFailsAt(self.verdict(), "manual_edit", "changed after its upload")

    def test_shelf_psx_replaced(self):
        self.w.nas[SHELF]["BPT_T1.psx"] = (PSX_SIZE, PSX_MTIME_NS // 10**9 + 5)
        self.assertFailsAt(self.verdict(), "manual_edit", "not the file the upload wrote")
        del self.w.nas[SHELF]["BPT_T1.psx"]
        self.assertFailsAt(self.verdict(), "manual_edit", "not the file the upload wrote")

    def test_shelf_unreachable_is_a_sentence(self):
        del self.w.nas[f"{SHELF}/BPT_T1.files"]
        self.assertFailsAt(self.verdict(), "manual_edit", "could not run")

    def test_newest_job_decides(self):
        newer = copy.deepcopy(self.w.jobs[0])
        newer.update(job_id="ME-2", created_at="2026-10-14T10:00:00")
        newer["projects"]["BPT_T1.psx"]["state"] = "editing"
        self.w.jobs.append(newer)
        self.assertFailsAt(self.verdict(), "manual_edit", "'editing'")

    def test_unreadable_upload_record(self):
        self.w.uploads.append({wg.UNREADABLE_KEY: "/x/UP-1.json", "error": "bad"})
        self.assertFailsAt(self.verdict(), "manual_edit", "/x/UP-1.json")

    def test_junk_records_do_not_crash(self):
        self.w.jobs.append({"job_id": "ME-0", "created_at": None, "projects": "x"})
        self.w.uploads.extend([None, {"items": "x"}, {"items": [None, 4]}])
        self.assertTrue(self.verdict()["passed"])


class Footage(Base):
    def test_missing_source_video(self):
        del self.w.sizes[VIDEO]
        self.assertFailsAt(self.verdict(), "footage", "missing or empty")

    def test_empty_source_video(self):
        self.w.sizes[VIDEO] = 0
        self.assertFailsAt(self.verdict(), "footage", "missing or empty")

    def test_resized_source_video(self):
        self.w.sizes[VIDEO] = VIDEO_BYTES + 1
        self.assertFailsAt(self.verdict(), "footage", "were pulled")

    def test_footage_pointing_at_workbench_path(self):
        self.w.rows[0]["video_location"] = f"{HOST}:{self.w.wb}/stage"
        self.assertFailsAt(self.verdict(), "footage", "not on the NAS archive")
        self.w.rows[0]["video_location"] = f"{self.w.wb}/stage"
        self.assertFailsAt(self.verdict(), "footage")

    def test_other_host(self):
        self.w.rows[0]["video_location"] = f"10.9.9.9:{VIDEO_DIR}"
        self.assertFailsAt(self.verdict(), "footage", "not on the NAS archive")

    def test_no_video_named(self):
        self.w.rows[0]["original_videos"] = " ; "
        self.assertFailsAt(self.verdict(), "footage", "names no source video")

    def test_missing_registry_row(self):
        self.w.rows[0]["readable_id"] = "RX"
        self.assertFailsAt(self.verdict(), "manual_edit")

    def test_multiple_parts_one_missing(self):
        self.w.rows[0]["original_videos"] = "v1.mp4;v2.mp4"
        self.assertFailsAt(self.verdict(), "footage", "v2.mp4")


class Frames(Base):
    def deposit(self):
        return self.w.batches[BATCH]["turns"][0]["verify"]["deposit"]["per_folder"]["BPT_T1_3D"]

    def test_deposit_without_strict_pass(self):
        self.deposit()["mode"] = "quick"
        self.assertFailsAt(self.verdict(), "frames", "no passing checksum match")
        self.deposit().update(mode="strict", passed=False)
        self.assertFailsAt(self.verdict(), "frames", "no passing checksum match")
        self.w.batches[BATCH]["turns"][0]["verify"] = None
        self.assertFailsAt(self.verdict(), "frames", "no passing checksum match")

    def test_frame_missing_on_shelf(self):
        del self.w.shelf_frames["f2.jpg"]
        self.assertFailsAt(self.verdict(), "frames", "f2.jpg")

    def test_frame_size_differs(self):
        self.w.shelf_frames["f1.jpg"] = (99, int(FRAME_STAMP))
        self.assertFailsAt(self.verdict(), "frames", "f1.jpg")

    def test_frame_newer_than_the_deposit(self):
        path = os.path.join(self.w.folder, "frames", "f1.jpg")
        later = datetime(2026, 10, 4, 10, 5, tzinfo=wg.AST).timestamp()
        os.utime(path, (later, later))
        self.w.shelf_frames["f1.jpg"] = (4, int(later))
        self.assertFailsAt(self.verdict(), "frames", "changed after the deposit")

    def test_frame_in_the_deposit_minute_is_older(self):
        path = os.path.join(self.w.folder, "frames", "f1.jpg")
        same = datetime(2026, 10, 4, 10, 0, 30, tzinfo=wg.AST).timestamp()
        os.utime(path, (same, same))
        self.w.shelf_frames["f1.jpg"] = (4, int(same))
        self.assertTrue(self.check(self.verdict(), "frames")["passed"])

    def test_no_frames_or_empty(self):
        shutil.rmtree(os.path.join(self.w.folder, "frames"))
        self.assertFailsAt(self.verdict(), "frames")
        os.makedirs(os.path.join(self.w.folder, "frames"))
        self.assertFailsAt(self.verdict(), "frames", "no frames")

    def test_bad_deposit_time(self):
        self.deposit()["checked_at"] = "yesterday"
        self.assertFailsAt(self.verdict(), "frames", "does not parse")

    def test_name_size_time_only_without_fresh_checksum(self):
        v = self.verdict()
        self.assertTrue(v["passed"])
        self.assertNotIn("fresh", self.check(v, "frames")["sentence"])

    def test_fresh_checksum_catches_content_difference_at_same_size(self):
        calls = []

        def fresh(local, remote, progress, cancel):
            calls.append((local, remote))
            return False, [">fc.......... f1.jpg"]

        v = self.verdict(fresh=fresh)
        self.assertFailsAt(v, "frames", "f1.jpg")
        self.assertEqual(calls, [(self.w.folder + "/frames/", SHELF + "/frames/")])

    def test_fresh_checksum_clean_passes_and_reports_progress(self):
        seen = []

        def fresh(_l, _r, progress, cancel):
            progress(0.5, "half")
            progress(1.0, "done")
            return True, []

        v = wg.check_folder(self.w.folder, self.w.deps(fresh=fresh), progress=lambda f, s: seen.append((f, s)))
        self.assertTrue(v["passed"])
        self.assertIn("fresh checksum", self.check(v, "frames")["sentence"])
        self.assertEqual(seen, [(0.5, "half"), (1.0, "done")])

    def test_fresh_checksum_not_run_when_an_earlier_check_failed(self):
        ran = []
        self.w.sizes[VIDEO] = 0
        v = self.verdict(fresh=lambda *a: ran.append(a) or (True, []))
        self.assertFailsAt(v, "footage")
        self.assertEqual(ran, [])

    def test_cancel_during_the_checksum(self):
        stop = []

        def fresh(_l, _r, progress, cancel):
            stop.append(True)
            self.assertFalse(cancel())
            stop.append("now")
            return False, ["the comparison was stopped before it finished"]

        flag = {"on": False}

        def cancel():
            flag["on"] = len(stop) > 1
            return flag["on"]

        v = wg.check_folder(self.w.folder, self.w.deps(fresh=fresh), cancel=cancel)
        item = self.check(v, "frames")
        self.assertIs(item["passed"], None)
        self.assertIn("stopped", item["sentence"])
        self.assertFalse(v["passed"])

    def test_folder_changed_while_the_checksum_ran(self):
        def fresh(local, _r, _p, _c):
            Path(local, "f1.jpg").write_bytes(b"changed!")
            return True, []

        v = self.verdict(fresh=fresh)
        self.assertFailsAt(v, "frames", "changed while it was being checked")

    def test_checksum_exception_is_a_sentence(self):
        def fresh(*_a):
            raise OSError("ssh dropped")

        self.assertFailsAt(self.verdict(fresh=fresh), "frames", "ssh dropped")


class Fingerprint(Base):
    def test_ignores_lock_files_and_tracks_content_size_and_time(self):
        base = wg.folder_fingerprint(self.w.folder)
        Path(self.w.folder, ".processing.lock").write_text("a different pid")
        Path(self.w.folder, "BPT_T1.files", "lock").write_text("x")
        self.assertEqual(wg.folder_fingerprint(self.w.folder), base)
        os.utime(os.path.join(self.w.folder, "BPT_T1.psx"), (1, 1))
        self.assertNotEqual(wg.folder_fingerprint(self.w.folder), base)

    def test_new_file_changes_it_and_a_stray_lock_elsewhere_counts(self):
        base = wg.folder_fingerprint(self.w.folder)
        Path(self.w.folder, "frames", "lock").write_text("x")
        self.assertNotEqual(wg.folder_fingerprint(self.w.folder), base)

    def test_symlink_and_unreadable_entries_do_not_crash(self):
        os.symlink("/nonexistent", os.path.join(self.w.folder, "dangling"))
        os.symlink("/tmp", os.path.join(self.w.folder, "dirlink"))
        self.assertEqual(len(wg.folder_fingerprint(self.w.folder)), 64)


class ListBatches(Base):
    def test_lists_running_batch_and_flags_it_newest_first(self):
        run_dir = os.path.join(self.w.wb, RUNNING, "turn001", "SHR_T2_3D")
        os.makedirs(run_dir)
        Path(run_dir, "x").write_bytes(b"1234")
        out = wg.list_batches(self.w.deps())
        self.assertEqual([b["batch_id"] for b in out], [RUNNING, BATCH])
        self.assertTrue(out[0]["running"])
        self.assertFalse(out[1]["running"])
        self.assertEqual(out[1]["status"], "done")
        self.assertEqual(out[1]["run_id"], "run_1")
        turn = out[1]["turns"][0]
        self.assertEqual((turn["turn"], turn["turn_id"], turn["turn_status"]), ("turn001", 1, "done"))
        self.assertEqual(turn["folders"], [{"path": self.w.folder, "folder": "BPT_T1_3D", "transect": "BPT_T1",
                                            "readable_ids": ["R1"], "shelf_path": SHELF, "bytes": 28}])
        self.assertEqual(out[0]["turns"][0]["folders"][0]["bytes"], 4)

    def test_batches_without_a_transect_folder_are_left_out(self):
        os.makedirs(os.path.join(self.w.wb, "batch_20260908-000000", "turn001"))
        os.makedirs(os.path.join(self.w.wb, "not_a_batch", "turn001", "AAA_T1_3D"))
        self.assertEqual([b["batch_id"] for b in wg.list_batches(self.w.deps())], [BATCH])

    def test_unreadable_batch_record_still_lists_the_folder(self):
        os.makedirs(os.path.join(self.w.wb, "batch_20260917-135901", "turn002", "MRS_T2_3D"))
        out = wg.list_batches(self.w.deps())
        odd = next(b for b in out if b["batch_id"] == "batch_20260917-135901")
        self.assertEqual(odd["status"], "")
        self.assertEqual(odd["turns"][0]["folders"][0]["shelf_path"], "")

    def test_symlinked_folder_and_edit_bench_not_listed(self):
        link = os.path.join(self.w.wb, BATCH, "turn001", "LNK_T1_3D")
        os.symlink(self.w.folder, link)
        os.makedirs(os.path.join(self.w.wb, "editbench", "BPT_T9_3D"))
        out = wg.list_batches(self.w.deps())
        self.assertEqual([f["folder"] for f in out[0]["turns"][0]["folders"]], ["BPT_T1_3D"])

    def test_empty_workbench(self):
        shutil.rmtree(self.w.wb)
        self.assertEqual(wg.list_batches(self.w.deps()), [])


class Clear(Base):
    def test_clears_a_fresh_passing_verdict_and_logs_one_row(self):
        v = self.verdict()
        out = wg.clear_folder(v, self.w.deps(), "LO")
        self.assertEqual(out["removed"], True, out)
        self.assertEqual(out["error"], "")
        self.assertEqual(out["bytes"], 28)
        self.assertEqual(out["path"], self.w.folder)
        self.assertFalse(os.path.exists(self.w.folder))
        self.assertTrue(os.path.isdir(os.path.dirname(self.w.folder)))
        self.assertEqual(len(self.w.log), 1)
        row = self.w.log[0]
        self.assertEqual(row["source_uri"], self.w.folder)
        self.assertEqual(row["destination_uri"], SHELF)
        self.assertIn("R1", row["purpose"])
        self.assertIn("LO", row["purpose"])
        self.assertEqual(row["status"], "deleted")

    def test_refuses_a_verdict_that_did_not_pass(self):
        self.w.sizes[VIDEO] = 0
        v = self.verdict()
        out = wg.clear_folder(v, self.w.deps(), "LO")
        self.assertFalse(out["removed"])
        self.assertTrue(out["error"])
        self.assertTrue(os.path.isdir(self.w.folder))

    def test_refuses_a_verdict_tampered_to_passed(self):
        self.w.sizes[VIDEO] = 0
        v = self.verdict()
        v["passed"] = True
        out = wg.clear_folder(v, self.w.deps(), "LO")
        self.assertFalse(out["removed"])
        for check in v["checks"]:
            check["passed"] = True
        out = wg.clear_folder(v, self.w.deps(), "LO")
        self.assertFalse(out["removed"])
        self.assertIn("no longer passes", out["error"])
        self.assertTrue(os.path.isdir(self.w.folder))

    def test_refuses_when_one_check_is_none_or_missing(self):
        v = self.verdict()
        v["checks"][-1]["passed"] = None
        self.assertFalse(wg.clear_folder(v, self.w.deps(), "LO")["removed"])
        v = self.verdict()
        v["checks"].pop()
        self.assertFalse(wg.clear_folder(v, self.w.deps(), "LO")["removed"])
        v = self.verdict()
        v["checks"] = "all good"
        self.assertFalse(wg.clear_folder(v, self.w.deps(), "LO")["removed"])
        self.assertTrue(os.path.isdir(self.w.folder))

    def test_refuses_a_verdict_older_than_six_hours(self):
        v = self.verdict()
        self.w.now = NOW + wg.VERDICT_MAX_AGE_S + 1
        out = wg.clear_folder(v, self.w.deps(), "LO")
        self.assertFalse(out["removed"])
        self.assertIn("older than six hours", out["error"])
        self.w.now = NOW + wg.VERDICT_MAX_AGE_S
        self.assertTrue(wg.clear_folder(v, self.w.deps(), "LO")["removed"])

    def test_refuses_a_verdict_from_the_future(self):
        v = self.verdict()
        self.w.now = NOW - 10
        self.assertFalse(wg.clear_folder(v, self.w.deps(), "LO")["removed"])

    def test_refuses_a_folder_changed_after_the_check(self):
        v = self.verdict()
        Path(self.w.folder, "frames", "f3.jpg").write_bytes(b"new")
        out = wg.clear_folder(v, self.w.deps(), "LO")
        self.assertFalse(out["removed"])
        self.assertTrue(os.path.isdir(self.w.folder))

    def test_refuses_a_same_size_edit_after_the_check(self):
        v = self.verdict()
        path = os.path.join(self.w.folder, "BPT_T1.psx")
        Path(path).write_bytes(b"54321")
        os.utime(path, ns=(1, 2))
        out = wg.clear_folder(v, self.w.deps(), "LO")
        self.assertFalse(out["removed"])

    def test_refuses_when_a_check_fails_again_now(self):
        v = self.verdict()
        for mutate, text in ((lambda: setattr(self.w, "live", True), "Not in use"),
                             (lambda: self.w.rows.append({"readable_id": "R7", "output_location": self.w.folder}),
                              "Nothing points in")):
            mutate()
            out = wg.clear_folder(v, self.w.deps(), "LO")
            self.assertFalse(out["removed"])
            self.assertIn(text, out["error"])
            self.w.live = False
            self.w.rows.pop() if text == "Nothing points in" else None
        self.w.uploads[0]["items"][0]["state"] = "interrupted"
        self.assertIn("Manual edit uploaded", wg.clear_folder(v, self.w.deps(), "LO")["error"])
        self.assertTrue(os.path.isdir(self.w.folder))

    def test_fresh_checksum_is_not_repeated_at_clear_time(self):
        ran = []
        v = self.verdict(fresh=lambda *a: ran.append(a) or (True, []))
        self.assertEqual(len(ran), 1)
        out = wg.clear_folder(v, self.w.deps(fresh=lambda *a: ran.append(a) or (True, [])), "LO")
        self.assertTrue(out["removed"], out)
        self.assertEqual(len(ran), 1)

    def test_running_batch_folder_is_never_cleared(self):
        run_dir = os.path.join(self.w.wb, RUNNING, "turn001", "BPT_T1_3D")
        os.makedirs(run_dir)
        v = self.verdict()
        v["path"] = run_dir
        self.assertFalse(wg.clear_folder(v, self.w.deps(), "LO")["removed"])
        self.assertTrue(os.path.isdir(run_dir))

    def test_verdict_path_outside_or_edit_bench_or_symlink(self):
        v = self.verdict()
        elsewhere = os.path.join(self.w.root, "other", BATCH, "turn001", "BPT_T1_3D")
        os.makedirs(elsewhere)
        bench = os.path.join(self.w.wb, "editbench", BATCH, "turn001", "BPT_T1_3D")
        os.makedirs(bench)
        for bad in (elsewhere, bench, self.w.wb, "/", "", None, 5):
            tampered = dict(v, path=bad)
            self.assertFalse(wg.clear_folder(tampered, self.w.deps(), "LO")["removed"], bad)
            if isinstance(bad, str) and bad:
                self.assertTrue(os.path.exists(bad))

    def test_bad_arguments(self):
        v = self.verdict()
        for bad in (None, [], "x", {}, {"path": 3}):
            self.assertFalse(wg.clear_folder(bad, self.w.deps(), "LO")["removed"])
        for bad_initials in ("", "l", "LOLOL", "lo", None, 5, "L1"):
            out = wg.clear_folder(v, self.w.deps(), bad_initials)
            self.assertFalse(out["removed"])
            self.assertIn("Initials", out["error"])
        self.assertTrue(os.path.isdir(self.w.folder))

    def test_missing_epoch_or_fingerprint(self):
        for key, value in (("checked_at_epoch", None), ("checked_at_epoch", True), ("checked_at_epoch", "now"),
                           ("fingerprint", ""), ("fingerprint", None)):
            v = self.verdict()
            v[key] = value
            self.assertFalse(wg.clear_folder(v, self.w.deps(), "LO")["removed"], (key, value))
        self.assertTrue(os.path.isdir(self.w.folder))

    def test_removal_failure_keeps_error_and_writes_no_row(self):
        v = self.verdict()
        deps = self.w.deps()

        def boom(_p):
            raise OSError("disk says no")

        deps.rmtree = boom
        out = wg.clear_folder(v, deps, "LO")
        self.assertFalse(out["removed"])
        self.assertIn("disk says no", out["error"])
        self.assertEqual(self.w.log, [])

    def test_log_failure_is_reported_after_removal(self):
        v = self.verdict()
        deps = self.w.deps()

        def broken(_row):
            raise OSError("log full")

        deps.append_log = broken
        out = wg.clear_folder(v, deps, "LO")
        self.assertTrue(out["removed"])
        self.assertIn("log full", out["error"])

    def test_no_log_writer_refuses_before_removing(self):
        v = self.verdict()
        deps = self.w.deps()
        deps.append_log = None
        self.assertFalse(wg.clear_folder(v, deps, "LO")["removed"])
        self.assertTrue(os.path.isdir(self.w.folder))

    def test_clearing_twice_removes_once(self):
        v = self.verdict()
        self.assertTrue(wg.clear_folder(v, self.w.deps(), "LO")["removed"])
        again = wg.clear_folder(v, self.w.deps(), "LO")
        self.assertFalse(again["removed"])
        self.assertEqual(len(self.w.log), 1)

    def test_siblings_are_untouched(self):
        sibling = os.path.join(self.w.wb, BATCH, "turn001", "SHR_T2_3D")
        os.makedirs(sibling)
        Path(sibling, "keep.txt").write_text("x")
        v = self.verdict()
        wg.clear_folder(v, self.w.deps(), "LO")
        self.assertTrue(os.path.exists(os.path.join(sibling, "keep.txt")))


class Readers(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vt-rec-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_load_records_skips_backups_and_conflicts_and_marks_unreadable(self):
        (self.tmp / "ME-1.json").write_text(json.dumps({"job_id": "ME-1"}))
        (self.tmp / "ME-1.pre-rewrite.json").write_text("{not json")
        (self.tmp / "ME-2 (Conflict copy).json").write_text("{not json")
        (self.tmp / "ME-3.json").write_text("{not json")
        (self.tmp / "ME-4.json").write_text("[1, 2]")
        (self.tmp / "UP-1.json").write_text("{}")
        records = wg.load_records(self.tmp, "ME")
        self.assertEqual(len(records), 3)
        self.assertEqual(records[0], {"job_id": "ME-1"})
        self.assertTrue(records[1][wg.UNREADABLE_KEY].endswith("ME-3.json"))
        self.assertIn("ME-4.json", records[2][wg.UNREADABLE_KEY])

    def test_missing_record_folder_is_empty(self):
        self.assertEqual(wg.load_records(self.tmp / "nope", "ME"), [])

    def test_load_json_errors_name_the_file(self):
        with self.assertRaises(ValueError) as ctx:
            wg.load_json(self.tmp / "absent.json")
        self.assertIn("absent.json", str(ctx.exception))

    def test_nas_listing_and_sizes_parse_and_chunk(self):
        calls = []

        def run(command, timeout=0):
            calls.append(command)
            if command.startswith("find"):
                return 0, "a.jpg\t5\t1700000000.5\nsub/b.jpg\t7\t1700000001.0\n", ""
            return 0, "".join(f"{i}\t/p/{i}\n" for i in range(1, 3)), ""

        self.assertEqual(wg.nas_listing_fn(run)("/shelf/frames"), {"a.jpg": (5, 1700000000), "sub/b.jpg": (7, 1700000001)})
        sizes = wg.nas_sizes_fn(run)([f"/p/{i}" for i in range(250)])
        self.assertEqual(sizes, {"/p/1": 1, "/p/2": 2})
        self.assertEqual(len([c for c in calls if c.startswith("stat")]), 3)
        self.assertEqual(wg.nas_sizes_fn(run)([]), {})

    def test_nas_listing_failure_and_garbage(self):
        with self.assertRaises(OSError):
            wg.nas_listing_fn(lambda c, timeout=0: (255, "", "refused"))("/x")
        with self.assertRaises(ValueError):
            wg.nas_listing_fn(lambda c, timeout=0: (0, "garbage\n", ""))("/x")

    def test_itemize_problems(self):
        out = ".d..t...... ./\n.f...p..... a.jpg\n>fc.t...... b.jpg\n>f+++++++++ c.jpg\n*deleting   d.jpg\n\n"
        self.assertEqual(wg._itemize_problems(out), [">fc.t...... b.jpg", ">f+++++++++ c.jpg", "*deleting   d.jpg"])

    def test_checksum_command_is_a_dry_run_at_idle_priority(self):
        cmd = wg._checksum_command("ssh -i k", "/tmp/list", "/a/frames/", "u@h:/s/frames/")
        self.assertEqual(cmd[:5], ["ionice", "-c3", "nice", "-n", "19"])
        for flag in ("--dry-run", "--checksum", "--itemize-changes", "-a", "--files-from=/tmp/list"):
            self.assertIn(flag, cmd)


class FreshChecksumChunking(unittest.TestCase):
    """fresh_checksum_fn with the rsync runner replaced: chunking, progress, stop and failure."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vt-chunk-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for i in range(450):
            Path(self.tmp, f"f{i:04d}.jpg").write_bytes(b"x" * 10)
        self.lists = []
        real = wg._run_chunk

        def fake_run(command, cancel):
            path = next(a for a in command if a.startswith("--files-from=")).split("=", 1)[1]
            self.lists.append(Path(path).read_bytes().split(b"\0")[:-1])
            return self.result(len(self.lists))

        self.result = lambda n: (True, [])
        wg._run_chunk = fake_run
        self.addCleanup(setattr, wg, "_run_chunk", real)

    def compare(self, **kw):
        return wg.fresh_checksum_fn("h", "u", "/k")(self.tmp + "/", "/shelf/frames/", **kw)

    def test_chunks_of_two_hundred_with_real_progress(self):
        seen = []
        clean, problems = self.compare(progress=lambda f, s: seen.append((round(f, 3), s)))
        self.assertEqual((clean, problems), (True, []))
        self.assertEqual([len(x) for x in self.lists], [200, 200, 50])
        self.assertEqual([f for f, _s in seen], [round(2000 / 4500, 3), round(4000 / 4500, 3), 1.0])
        self.assertIn("450 of 450", seen[-1][1])
        self.assertEqual(sorted(sum(self.lists, [])), sorted(f"f{i:04d}.jpg".encode() for i in range(450)))

    def test_difference_stops_at_the_chunk_that_found_it(self):
        self.result = lambda n: (False, [">fc.......... f0001.jpg"]) if n == 2 else (True, [])
        clean, problems = self.compare()
        self.assertFalse(clean)
        self.assertEqual(len(self.lists), 2)
        self.assertIn("f0001.jpg", problems[0])

    def test_cancel_stops_before_the_next_chunk(self):
        state = {"n": 0}

        def cancel():
            state["n"] += 1
            return state["n"] > 1

        clean, problems = self.compare(cancel=cancel)
        self.assertFalse(clean)
        self.assertEqual(len(self.lists), 1)
        self.assertIn("stopped", problems[0])

    def test_temp_list_files_are_removed(self):
        before = set(os.listdir(tempfile.gettempdir()))
        self.compare()
        leftover = [n for n in set(os.listdir(tempfile.gettempdir())) - before if n.endswith(".files-from")]
        self.assertEqual(leftover, [])


class Reality(unittest.TestCase):
    """_run_chunk against a real child process: cancel kills it, a non-zero exit is a problem line."""

    def test_cancel_kills_a_running_command(self):
        import time
        started = time.monotonic()
        wg_poll = wg.CHECKSUM_POLL_S
        wg.CHECKSUM_POLL_S = 0.1
        try:
            clean, lines = wg._run_chunk(["sleep", "30"], lambda: True)
        finally:
            wg.CHECKSUM_POLL_S = wg_poll
        self.assertFalse(clean)
        self.assertIn("stopped", lines[0])
        self.assertLess(time.monotonic() - started, 5)

    def test_nonzero_exit_is_a_problem(self):
        clean, lines = wg._run_chunk(["sh", "-c", "echo '>f+++++++++ x'; echo oops >&2; exit 23"], None)
        self.assertFalse(clean)
        self.assertEqual(lines[0], ">f+++++++++ x")
        self.assertIn("exit 23", lines[1])

    def test_clean_run(self):
        self.assertEqual(wg._run_chunk(["sh", "-c", "echo '.d..t...... ./'"], None), (True, []))


if __name__ == "__main__":
    unittest.main()
