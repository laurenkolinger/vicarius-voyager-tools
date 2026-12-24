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

HOST = "192.0.2.5"  # a documentation address (RFC 5737), never a real host
BATCH = "batch_20261001-024859"
RUNNING = "batch_20261016-225420"
SHELF = "/volume6/Archive8_12TB/driver_deposits/run1/BPT_T1_3D"
VIDEO_DIR = "/volume5/Archive/2026/site"
VIDEO = f"{VIDEO_DIR}/v1.mp4"
VIDEO_BYTES = 1234
FRAME_STAMP = datetime(2026, 10, 4, 9, 0, tzinfo=wg.AST).timestamp()
NOW = datetime(2026, 10, 19, 12, 0, tzinfo=wg.AST).timestamp()
PSX_SIZE, PSX_MTIME_NS = 5, 1_791_000_000 * 10**9 + 7
FILE_NS = 1_791_000_001 * 10**9 + 123_456_789
FILES = {"a.bin": (10, FILE_NS)}


def identity_of(files: dict, psx_size: int = PSX_SIZE, psx_mtime_ns: int = PSX_MTIME_NS) -> dict:
    """The uploaded_identity a manual edit job records for a project made of `files` {rel: (bytes, mtime_ns)}."""
    return {**wg.project_digest(files), "psx_size": psx_size, "psx_mtime_ns": psx_mtime_ns}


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
        self.unreadable = 0
        self.log: list[dict] = []
        self.batches = {BATCH: self.batch_record(), RUNNING: {"batch_id": RUNNING, "status": "running", "turns": []}}
        self.rows = [{"readable_id": "R1", "video_location": f"{HOST}:{VIDEO_DIR}", "original_videos": "v1.mp4",
                      "processing_location": f"{HOST}:{SHELF}", "manual_edit_status": "done"}]
        self.jobs = [self.job_record()]
        self.uploads = [self.upload_record()]
        self.nas = {SHELF: {"BPT_T1.psx": (PSX_SIZE, PSX_MTIME_NS // 10**9)}}
        self.shelf_files = {**FILES, "lock": (1, 1)}
        self.shelf_psx = (PSX_SIZE, PSX_MTIME_NS)
        self.projects = {(SHELF, "BPT_T1.psx"): (self.shelf_files, lambda: self.shelf_psx)}
        self.sizes = {VIDEO: VIDEO_BYTES}
        self.fresh = None
        self.build_folder()

    # ---- builders ----
    def batch_record(self) -> dict:
        return {"batch_id": BATCH, "lane": "voyager1", "status": "done", "run_id": "run_1", "turns": [{
            "id": 1, "status": "done", "shelf": {"BPT_T1_3D": SHELF},
            "deposit_set": [{"processing_location": f"/x/BPT_T1_3D", "readable_ids": ["R1"]}],
            "source_sizes": {VIDEO: VIDEO_BYTES},
            "verify": {"pull": {"sources_intact": {"ok": True}}, "deposit": {"per_folder": {"BPT_T1_3D": {
                "passed": True, "mode": "strict", "checked_at": "2026-10-04 10:00 AST"}}}}}]}

    def job_record(self) -> dict:
        return {"job_id": "ME-1", "created_at": "2026-10-12T10:00:00", "phase": "done", "rows": [],
                "projects": {"BPT_T1.psx": {"state": "done", "uploaded_at": "2026-10-13T09:00:00-04:00",
                                            "uploaded_identity": identity_of(FILES)}}}

    def upload_record(self) -> dict:
        return {"upload_id": "UP-1", "created_at": "2026-10-13T09:00:00-04:00",
                "items": [{"job_id": "ME-1", "psx": "BPT_T1.psx", "state": "uploaded", "shelf_path": SHELF,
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

        def project(shelf, psx):
            if (shelf, psx) not in self.projects:
                raise OSError(f"no such NAS project {shelf}/{psx}")
            files, psx_fn = self.projects[(shelf, psx)]
            size, mtime_ns = psx_fn()
            return {**wg.project_digest(files), "psx_size": size, "psx_mtime_ns": mtime_ns}

        return wg.Deps(
            workbench_root=self.wb, excluded_roots={"the Edit bench": os.path.join(self.wb, "editbench")},
            nas_host=HOST, source_roots=["/volume5/Archive"], running_batch=RUNNING, rows=self.rows, jobs=self.jobs,
            uploads=self.uploads, load_batch=load_batch, nas_listing=listing,
            nas_sizes=lambda paths: {p: self.sizes[p] for p in paths if p in self.sizes},
            nas_project=project, is_live=lambda _row: self.live,
            processes_inside=lambda _p: (list(self.users), self.unreadable),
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
        self.assertEqual(wg.CHECK_LABELS, {
            "place": "In a finished batch", "in_use": "Not in use", "pointers": "No links into it",
            "manual_edit": "Edit uploaded and verified", "footage": "Footage on the NAS",
            "frames": "Frames match the Shelf"})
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
        late["created_at"] = "2026-10-16T15:00:00-04:00"
        late["items"][0].update(state="interrupted", finished_at="2026-10-16T15:41:25")
        self.w.uploads.append(late)
        self.assertFailsAt(self.verdict(), "manual_edit", "'interrupted'")

    def test_registry_row_not_done_or_not_on_shelf(self):
        self.w.rows[0]["manual_edit_status"] = "pending"
        self.assertFailsAt(self.verdict(), "manual_edit", "R1")
        self.w.rows[0].update(manual_edit_status="done", processing_location=f"{HOST}:/somewhere/else")
        self.assertFailsAt(self.verdict(), "manual_edit", "R1")

    def test_shelf_project_changed_after_upload(self):
        self.w.shelf_files["extra.bin"] = (3, 9)
        self.assertFailsAt(self.verdict(), "manual_edit", "changed after its upload")

    def test_shelf_files_resized(self):
        self.w.shelf_files["a.bin"] = (11, FILE_NS)
        self.assertFailsAt(self.verdict(), "manual_edit", "changed after its upload")

    def test_shelf_psx_replaced(self):
        self.w.shelf_psx = (PSX_SIZE, PSX_MTIME_NS + 5 * 10**9)
        self.assertFailsAt(self.verdict(), "manual_edit", "not the file the upload wrote")
        self.w.shelf_psx = (PSX_SIZE, PSX_MTIME_NS + 1)
        self.assertFailsAt(self.verdict(), "manual_edit", "not the file the upload wrote")
        self.w.shelf_psx = (None, None)
        self.assertFailsAt(self.verdict(), "manual_edit", "not the file the upload wrote")

    def test_shelf_unreachable_is_a_sentence(self):
        del self.w.projects[(SHELF, "BPT_T1.psx")]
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
        self.w.rows[0]["video_location"] = f"198.51.100.9:{VIDEO_DIR}"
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
                              "No links into it")):
            mutate()
            out = wg.clear_folder(v, self.w.deps(), "LO")
            self.assertFalse(out["removed"])
            self.assertIn(text, out["error"])
            self.w.live = False
            self.w.rows.pop() if text == "No links into it" else None
        self.w.uploads[0]["items"][0]["state"] = "interrupted"
        self.assertIn("Edit uploaded and verified", wg.clear_folder(v, self.w.deps(), "LO")["error"])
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

    def test_removal_failure_writes_a_partial_row_naming_the_error(self):
        v = self.verdict()
        deps = self.w.deps()

        def boom(_p):
            raise OSError("disk says no")

        deps.rmtree = boom
        out = wg.clear_folder(v, deps, "LO")
        self.assertFalse(out["removed"])
        self.assertIn("disk says no", out["error"])
        self.assertIn("partial row", out["error"])
        self.assertEqual(len(self.w.log), 1)
        row = self.w.log[0]
        self.assertEqual(row["status"], "partial")
        self.assertIn("disk says no", row["notes"])
        self.assertEqual(row["source_uri"], self.w.folder)

    def test_partial_row_that_cannot_be_written_is_reported(self):
        v = self.verdict()
        deps = self.w.deps()
        deps.rmtree = lambda _p: (_ for _ in ()).throw(OSError("disk says no"))
        deps.append_log = lambda _r: (_ for _ in ()).throw(OSError("log full"))
        out = wg.clear_folder(v, deps, "LO")
        self.assertFalse(out["removed"])
        self.assertIn("disk says no", out["error"])
        self.assertIn("log full", out["error"])

    def test_a_refusal_before_removal_writes_no_row(self):
        v = self.verdict()
        deps = self.w.deps()
        deps.is_live = lambda _row: True
        self.assertFalse(wg.clear_folder(v, deps, "LO")["removed"])
        self.assertEqual(self.w.log, [])

    def test_log_row_carries_the_whole_checksum_evidence(self):
        v = self.verdict(fresh=lambda *a: (True, []))
        frames = self.check(v, "frames")["sentence"]
        self.assertIn("fresh checksum of every frame matched", frames)
        self.assertTrue(wg.clear_folder(v, self.w.deps(), "LO")["removed"])
        notes = self.w.log[0]["notes"]
        self.assertIn(frames.rstrip("."), notes)
        self.assertIn(v["checked_at"], notes)
        self.assertIn("Rechecked at the click", notes)
        self.assertEqual(notes.count("match the Shelf by name, size and time"), 2)
        self.assertNotIn("..", notes)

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



class OtherFiles(Base):
    """Files outside frames/ and the project bundle are compared too."""

    def add(self, rel, body=b"zz", when=FRAME_STAMP):
        path = os.path.join(self.w.folder, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Path(path).write_bytes(body)
        os.utime(path, (when, when))
        return path

    def test_unmatched_file_newer_than_the_deposit_fails_by_name(self):
        later = datetime(2026, 10, 12, 8, 0, tzinfo=wg.AST).timestamp()
        self.add("reports/notes.txt", when=later)
        self.assertFailsAt(self.verdict(), "frames", "reports/notes.txt")

    def test_file_matching_the_shelf_passes_even_when_newer(self):
        later = datetime(2026, 10, 12, 8, 0, tzinfo=wg.AST).timestamp()
        self.add("notes.txt", when=later)
        self.w.nas[SHELF]["notes.txt"] = (2, int(later))
        v = self.verdict()
        self.assertTrue(v["passed"], v["checks"])
        self.assertIn("1 other files", self.check(v, "frames")["sentence"])

    def test_file_older_than_the_deposit_passes_without_a_shelf_copy(self):
        self.add("old/log.txt")
        self.assertTrue(self.verdict()["passed"])

    def test_same_name_different_size_and_newer_fails(self):
        later = datetime(2026, 10, 12, 8, 0, tzinfo=wg.AST).timestamp()
        self.add("notes.txt", when=later)
        self.w.nas[SHELF]["notes.txt"] = (99, int(later))
        self.assertFailsAt(self.verdict(), "frames", "notes.txt")

    def test_bundle_locks_and_venv_are_not_compared(self):
        later = datetime(2026, 10, 12, 8, 0, tzinfo=wg.AST).timestamp()
        self.add("BPT_T1.files/extra.bin", when=later)
        self.add(".venv/lib/site.py", when=later)
        self.add(".processing.lock", when=later)
        self.add("BPT_T1.files/lock", when=later)
        v = self.verdict()
        self.assertTrue(v["passed"], v["checks"])
        self.assertIn("0 other files", self.check(v, "frames")["sentence"])

    def test_a_venv_below_the_top_is_compared(self):
        later = datetime(2026, 10, 12, 8, 0, tzinfo=wg.AST).timestamp()
        self.add("tools/.venv/x.py", when=later)
        self.assertFailsAt(self.verdict(), "frames", "tools/.venv/x.py")


class WalkErrors(Base):
    @unittest.skipIf(os.geteuid() == 0, "root can read a folder with no permissions")
    def test_unreadable_subfolder_raises_with_its_name(self):
        hidden = os.path.join(self.w.folder, "frames", "hidden")
        os.makedirs(hidden)
        os.chmod(hidden, 0)
        self.addCleanup(os.chmod, hidden, 0o755)
        for call in (wg.local_listing, wg.folder_fingerprint):
            with self.assertRaises(OSError) as ctx:
                call(os.path.join(self.w.folder, "frames"))
            self.assertIn(hidden, str(ctx.exception))
            self.assertIn("cannot be read", str(ctx.exception))

    @unittest.skipIf(os.geteuid() == 0, "root can read a folder with no permissions")
    def test_unreadable_folder_fails_the_place_check_with_a_sentence(self):
        hidden = os.path.join(self.w.folder, "hidden")
        os.makedirs(hidden)
        os.chmod(hidden, 0)
        self.addCleanup(os.chmod, hidden, 0o755)
        self.assertFailsAt(self.verdict(), "place", hidden)

    def test_walk_error_handler_names_the_folder(self):
        with self.assertRaises(OSError) as ctx:
            wg.raise_walk_error(PermissionError(13, "Permission denied", "/x/y"))
        self.assertIn("/x/y", str(ctx.exception))

    def test_checksum_file_walk_raises_on_error(self):
        self.assertIn("onerror=raise_walk_error", Path(wg.__file__).read_text(encoding="utf-8"))
        with self.assertRaises(OSError):
            wg.fresh_checksum_fn("h", "u", "/k")(os.path.join(self.w.root, "nope") + "/", "/s/")


class UploadAttempts(Base):
    def attempt(self, created, state, job="ME-1", **extra):
        record = {"upload_id": "UP-X", "created_at": created,
                  "items": [dict(self.w.uploads[0]["items"][0], job_id=job, state=state, **extra)]}
        self.w.uploads.append(record)
        return record

    def test_newer_queued_attempt_fails_even_without_finished_time(self):
        self.attempt("2026-10-14T09:00:00-04:00", "queued", finished_at=None)
        self.assertFailsAt(self.verdict(), "manual_edit", "'queued'")

    def test_older_failed_attempt_does_not_matter(self):
        self.attempt("2026-10-12T09:00:00-04:00", "interrupted", finished_at="2026-10-20T00:00:00")
        self.assertTrue(self.verdict()["passed"])

    def test_creation_time_decides_across_offsets(self):
        self.attempt("2026-10-13T08:30:00-06:00", "interrupted")
        self.assertFailsAt(self.verdict(), "manual_edit", "'interrupted'")

    def test_attempt_of_another_job_or_psx_is_ignored(self):
        self.attempt("2026-10-15T09:00:00-04:00", "interrupted", job="ME-9")
        self.attempt("2026-10-15T09:00:00-04:00", "interrupted", psx="OTHER.psx")
        self.assertTrue(self.verdict()["passed"])

    def test_attempt_without_a_creation_time_fails_with_a_sentence(self):
        self.attempt(None, "uploaded")
        self.assertFailsAt(self.verdict(), "manual_edit", "creation time")


def reference_identity(folder: str) -> dict:
    """The digest exactly as manualedit/jobstore.py project_identity builds it, over a real folder."""
    import hashlib
    lock = Path(folder) / "lock"
    lines, count, total = [], 0, 0
    for root, dirs, files in os.walk(folder):
        dirs.sort()
        for name in sorted(files):
            path = Path(root) / name
            if path == lock:
                continue
            st = os.lstat(path)
            count += 1
            total += st.st_size
            lines.append(f"{path.relative_to(folder)}|{st.st_size}|{st.st_mtime_ns}")
    return {"files_count": count, "files_bytes": total,
            "files_digest": hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()}


class ShelfDigest(Base):
    def test_digest_matches_the_job_store_over_a_nested_folder(self):
        bundle = os.path.join(self.w.root, "bundle")
        entries = {}
        for rel in ("b.bin", "a/z.bin", "a/b/c.bin", "a.bin", "lock", "a/lock", "B/x", "a-b/y", "a/b/Z"):
            path = os.path.join(bundle, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            Path(path).write_bytes(rel.encode())
            os.utime(path, ns=(1, 1_700_000_000_123_456_789 + len(rel)))
            st = os.lstat(path)
            entries[rel] = (st.st_size, st.st_mtime_ns)
        self.assertEqual(wg.project_digest(entries), reference_identity(bundle))

    def test_empty_bundle(self):
        self.assertEqual(wg.project_digest({})["files_count"], 0)

    def test_times_are_read_as_exact_decimals(self):
        self.assertEqual(wg.parse_epoch_ns("1791497165.3980415590"), 1791497165398041559)
        self.assertEqual(wg.parse_epoch_ns("5"), 5 * 10**9)
        self.assertEqual(wg.parse_epoch_ns("5.1"), 5_100_000_000)
        for bad in ("", "x", "1.x", "-1.5", "1e9"):
            with self.assertRaises(ValueError):
                wg.parse_epoch_ns(bad)

    def test_nas_project_reader_builds_the_identity_from_find_output(self):
        calls = []

        def run(command, timeout=0):
            calls.append(command)
            if "-maxdepth 1" in command:
                return 0, "BPT_T1.psx\t106\t1791497165.3980415590\nother.txt\t3\t1.5\n", ""
            return 0, "z/b.tif\t7\t1790853374.0431387430\na.zip\t5\t1790853425.4547357250\nlock\t1\t2.0\n", ""

        got = wg.nas_project_fn(run)("/s/BPT_T1_3D", "BPT_T1.psx")
        self.assertEqual(got["psx_size"], 106)
        self.assertEqual(got["psx_mtime_ns"], 1791497165398041559)
        self.assertEqual(got["files_count"], 2)
        self.assertEqual(got["files_bytes"], 12)
        self.assertEqual(got["files_digest"], wg.project_digest(
            {"z/b.tif": (7, 1790853374043138743), "a.zip": (5, 1790853425454735725)})["files_digest"])
        self.assertIn("/s/BPT_T1_3D/BPT_T1.files", calls[0])
        self.assertIn("%T@", calls[0])

    def test_missing_project_file_reads_as_none(self):
        run = lambda c, timeout=0: (0, "" if "-maxdepth 1" in c else "a\t1\t1.0\n", "")
        self.assertIsNone(wg.nas_project_fn(run)("/s", "P.psx")["psx_size"])

    def test_nas_project_failures_are_sentences(self):
        with self.assertRaises(OSError) as ctx:
            wg.nas_project_fn(lambda c, timeout=0: (255, "", "timed out"))("/s", "P.psx")
        self.assertIn("did not answer", str(ctx.exception))
        with self.assertRaises(OSError):
            wg.nas_project_fn(lambda c, timeout=0: (1, "", "No such file"))("/s", "P.psx")

    def test_same_count_bytes_and_psx_but_different_times_fails(self):
        self.w.shelf_files["a.bin"] = (10, FILE_NS + 1)
        self.assertFailsAt(self.verdict(), "manual_edit", "different file times")

    def test_identity_without_a_digest_fails(self):
        project = self.w.jobs[0]["projects"]["BPT_T1.psx"]
        del project["uploaded_identity"]["files_digest"]
        self.assertFailsAt(self.verdict(), "manual_edit", "no content digest")

    def test_matching_digest_passes_with_the_lock_left_out(self):
        self.w.shelf_files["lock"] = (999, 5)
        self.assertTrue(self.verdict()["passed"])


class FootageEvidence(Base):
    def test_pull_record_that_says_sources_were_not_intact_fails(self):
        self.w.batches[BATCH]["turns"][0]["verify"]["pull"]["sources_intact"]["ok"] = False
        self.assertFailsAt(self.verdict(), "footage", "not intact")

    def test_missing_or_odd_pull_record_does_not_fail(self):
        for pull in (None, {}, {"sources_intact": None}, {"sources_intact": {}}, "x"):
            self.w.batches[BATCH]["turns"][0]["verify"]["pull"] = pull
            self.assertTrue(self.verdict()["passed"], pull)

    def test_video_without_a_recorded_size_still_needs_bytes(self):
        self.w.batches[BATCH]["turns"][0]["source_sizes"] = {}
        self.assertTrue(self.verdict()["passed"])
        self.w.sizes[VIDEO] = 0
        self.assertFailsAt(self.verdict(), "footage", "missing or empty")

    def test_stat_follows_links_and_ssh_failure_is_not_a_missing_file(self):
        commands = []

        def run(command, timeout=0):
            commands.append(command)
            return 255, "", "ssh: connect to host failed"

        with self.assertRaises(OSError) as ctx:
            wg.nas_sizes_fn(run)(["/p/v.mp4"])
        self.assertIn("did not answer", str(ctx.exception))
        self.assertIn("stat -L", commands[0])

    def test_missing_file_is_absent_and_other_failures_raise(self):
        run = lambda c, timeout=0: (1, "5\t/p/a\n", "stat: cannot stat '/p/b'")
        self.assertEqual(wg.nas_sizes_fn(run)(["/p/a", "/p/b"]), {"/p/a": 5})
        with self.assertRaises(OSError):
            wg.nas_sizes_fn(lambda c, timeout=0: (127, "", "stat: not found"))(["/p/a"])

    def test_unreachable_nas_is_a_could_not_run_sentence(self):
        deps = self.w.deps()
        deps.nas_sizes = wg.nas_sizes_fn(lambda c, timeout=0: (255, "", "refused"))
        v = wg.check_folder(self.w.folder, deps)
        self.assertFailsAt(v, "footage", "did not answer")

    def test_ssh_timeout_becomes_the_nas_did_not_answer(self):
        import subprocess
        real = wg.subprocess.run
        wg.subprocess.run = lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("ssh", 5))
        self.addCleanup(setattr, wg.subprocess, "run", real)
        with self.assertRaises(OSError) as ctx:
            wg.ssh_runner("h", "u", "/k")("true", timeout=5)
        self.assertIn("did not answer within 5 seconds", str(ctx.exception))


class RunningBatch(Base):
    def test_batch_record_saying_running_is_refused_even_without_current(self):
        self.w.batches[BATCH]["status"] = "running"
        self.assertFailsAt(self.verdict(), "place", "says the batch is running")

    def test_running_record_is_refused_when_current_names_another_batch(self):
        self.w.batches[BATCH]["status"] = "running"
        deps = self.w.deps()
        deps.running_batch = "batch_20990101-000000"
        self.assertIn("running", wg.check_folder(self.w.folder, deps)["checks"][0]["sentence"])
        deps.running_batch = ""
        self.assertFalse(wg.check_folder(self.w.folder, deps)["passed"])

    def test_other_lane_is_refused(self):
        for lane in ("voyager2", None, ""):
            self.w.batches[BATCH]["lane"] = lane
            self.assertFailsAt(self.verdict(), "place", "not a Voyager 1 batch")


class ExcludedRoots(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vt-bench-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        real = wg.MANUAL_EDIT_SETTINGS
        wg.MANUAL_EDIT_SETTINGS = self.tmp / "settings.json"
        self.addCleanup(setattr, wg, "MANUAL_EDIT_SETTINGS", real)

    def test_admin_setting_and_every_job_bench_are_protected(self):
        wg.MANUAL_EDIT_SETTINGS.write_text(json.dumps({"edit_bench_default": "/mnt/x/editbench"}))
        jobs = [{"job_id": "ME-1", "edit_bench": "/mnt/y/bench"}, {"job_id": "ME-2", "edit_bench": "relative"},
                {"job_id": "ME-3"}, None, {"job_id": "ME-4", "edit_bench": 5}]
        roots = wg.edit_bench_roots(jobs)
        self.assertEqual(sorted(roots.values()), ["/mnt/x/editbench", "/mnt/y/bench"])
        self.assertIn("ME-1", " ".join(roots))

    def test_unreadable_settings_raise_a_sentence_naming_the_file(self):
        with self.assertRaises(ValueError) as ctx:
            wg.edit_bench_roots([])
        self.assertIn("settings.json", str(ctx.exception))

    def test_excluded_roots_merge_without_duplicates(self):
        wg.MANUAL_EDIT_SETTINGS.write_text(json.dumps({"edit_bench_default": "/wb/editbench"}))
        defaults = {"voyager2_stage_root": "/wb/v2", "vigil_stage_root": "/wb/vigil"}
        got = wg._excluded_roots({"inflight_dir": "/wb/.t"}, defaults, "/wb", [{"job_id": "J", "edit_bench": "/other/bench"}])
        self.assertEqual(sorted(got.values()), ["/other/bench", "/wb/.t", "/wb/editbench", "/wb/v2", "/wb/vigil"])

    def test_missing_nas_keys_are_a_value_error(self):
        wg.MANUAL_EDIT_SETTINGS.write_text("{}")
        with self.assertRaises(ValueError):
            wg._excluded_roots({}, {}, "/wb", [])


class ProcessScan(Base):
    def test_unreadable_count_is_in_the_sentence_and_does_not_fail(self):
        self.w.unreadable = 7
        v = self.verdict()
        self.assertTrue(v["passed"])
        self.assertIn("7 processes could not be read", self.check(v, "in_use")["sentence"])

    def test_real_scan_returns_hits_and_a_count(self):
        hits, unreadable = wg.processes_inside(self.w.folder)
        self.assertEqual(hits, [])
        self.assertIsInstance(unreadable, int)
        self.assertGreaterEqual(unreadable, 0)


class RealDepsErrors(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vt-real-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def patch(self, name, value):
        real = getattr(wg, name)
        setattr(wg, name, value)
        self.addCleanup(setattr, wg, name, real)

    def test_registry_folder_joins_sys_path_once(self):
        (self.tmp / "registry.py").write_text("def load():\n    return []\n")
        self.patch("REGISTRY_LIB_DIR", self.tmp)
        saved = list(sys.path)
        self.addCleanup(lambda: sys.path.__setitem__(slice(None), saved))
        sys.modules.pop("registry", None)
        self.addCleanup(sys.modules.pop, "registry", None)
        wg._import_registry()
        wg._import_registry()
        self.assertEqual(sys.path.count(str(self.tmp)), 1)

    def test_missing_registry_is_a_value_error(self):
        self.patch("REGISTRY_LIB_DIR", self.tmp)
        sys.modules.pop("registry", None)
        saved = list(sys.path)
        self.addCleanup(lambda: sys.path.__setitem__(slice(None), saved))
        sys.path[:] = [p for p in sys.path if not (Path(p or ".") / "registry.py").exists()]
        with self.assertRaises(ValueError) as ctx:
            wg._import_registry()
        self.assertIn(str(self.tmp), str(ctx.exception))

    def test_bad_nas_yaml_is_a_value_error_naming_the_file(self):
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.skipTest("PyYAML is not installed for this interpreter")
        for text in ("", "defaults: {}\n", "- a\n", "defaults: [unclosed"):
            path = self.tmp / "nas.yaml"
            path.write_text(text)
            self.patch("NAS_YAML", path)
            with self.assertRaises(ValueError) as ctx:
                wg._nas_config()
            self.assertIn("nas.yaml", str(ctx.exception))

    def test_unreadable_running_batch_is_a_value_error(self):
        runs = self.tmp / "runs"
        (runs / "current").mkdir(parents=True)
        self.patch("RUNS_DIR", runs)
        with self.assertRaises(ValueError):
            wg._running_batch()


class ChecksumTimeouts(unittest.TestCase):
    def test_ssh_and_rsync_carry_keepalive_and_io_timeouts(self):
        cmd = wg._checksum_command("ssh", "/tmp/l", "/a/", "u@h:/s/")
        self.assertIn("--timeout=600", cmd)
        seen = []
        real = wg._run_chunk
        wg._run_chunk = lambda command, cancel: seen.append(command) or (True, [])
        self.addCleanup(setattr, wg, "_run_chunk", real)
        tmp = tempfile.mkdtemp(prefix="vt-keep-")
        self.addCleanup(shutil.rmtree, tmp, True)
        Path(tmp, "f.jpg").write_bytes(b"x")
        wg.fresh_checksum_fn("h", "u", "/k")(tmp + "/", "/s/")
        rsh = seen[0][seen[0].index("-e") + 1]
        self.assertIn("ServerAliveInterval=30", rsh)
        self.assertIn("ServerAliveCountMax=6", rsh)

    def test_timeout_partial_transfer_and_failed_start_are_never_clean(self):
        poll, limit = wg.CHECKSUM_POLL_S, wg.CHECKSUM_CHUNK_TIMEOUT_S
        wg.CHECKSUM_POLL_S, wg.CHECKSUM_CHUNK_TIMEOUT_S = 0.1, 0.3
        self.addCleanup(setattr, wg, "CHECKSUM_POLL_S", poll)
        self.addCleanup(setattr, wg, "CHECKSUM_CHUNK_TIMEOUT_S", limit)
        clean, lines = wg._run_chunk(["sleep", "30"], None)
        self.assertFalse(clean)
        self.assertIn("stopped", lines[0])
        clean, lines = wg._run_chunk(["sh", "-c", "echo 'rsync: partial transfer' >&2; exit 23"], None)
        self.assertFalse(clean)
        self.assertIn("exit 23", lines[0])
        clean, lines = wg._run_chunk(["/nonexistent/rsync-binary"], None)
        self.assertFalse(clean)
        self.assertIn("could not start", lines[0])

if __name__ == "__main__":
    unittest.main()
