#!/usr/bin/env python3
"""
Module: tests/test_clear_finished_workbench.py
Purpose: Tests for scripts/clear_finished_workbench.py, the command line over
         voyagertools.workbench_gates: argument rules, the dry run, --yes,
         the second pass and the processing log rows.
Inputs:  the fake Workbench of tests/test_workbench_gates.py; no ssh, no NAS.
Outputs: unittest results; every temporary folder is removed in tearDown.

Run from the clone root:
    /usr/bin/python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from test_workbench_gates import BATCH, FILE_NS, PSX_MTIME_NS, SHELF, VIDEO, World, identity_of  # noqa: E402
from voyagertools import workbench_gates as wg  # noqa: E402

spec = importlib.util.spec_from_file_location("clear_finished_workbench", HERE.parent / "scripts" / "clear_finished_workbench.py")
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)


def second_folder(world: World, name: str = "SHR_T2_3D", good: bool = True) -> str:
    """A second transect folder in turn 001 with its own records; when `good` is False its upload is still running."""
    transect = name.removesuffix("_3D")
    shelf = SHELF.replace("BPT_T1_3D", name)
    path = os.path.join(world.wb, BATCH, "turn001", name)
    os.makedirs(os.path.join(path, "frames"))
    os.makedirs(os.path.join(path, f"{transect}.files"))
    Path(path, f"{transect}.psx").write_bytes(b"12345")
    Path(path, f"{transect}.files", "a.bin").write_bytes(b"0123456789")
    frame = os.path.join(path, "frames", "f1.jpg")
    Path(frame).write_bytes(b"aaaa")
    os.utime(frame, (wg_stamp(), wg_stamp()))
    turn = world.batches[BATCH]["turns"][0]
    turn["shelf"][name] = shelf
    turn["deposit_set"].append({"processing_location": f"/x/{name}", "readable_ids": ["R2"]})
    turn["verify"]["deposit"]["per_folder"][name] = {"passed": True, "mode": "strict", "checked_at": "2026-10-04 10:00 AST"}
    world.rows.append({"readable_id": "R2", "video_location": world.rows[0]["video_location"], "original_videos": "v1.mp4",
                       "processing_location": f"{world.rows[0]['processing_location'].split(':')[0]}:{shelf}",
                       "manual_edit_status": "done"})
    files = {"a.bin": (10, FILE_NS)}
    project = {"state": "done", "uploaded_at": "2026-10-13T09:00:00-04:00", "uploaded_identity": identity_of(files)}
    world.jobs.append({"job_id": "ME-2", "created_at": "2026-10-12T11:00:00", "phase": "done", "rows": [],
                       "projects": {f"{transect}.psx": project}})
    world.uploads.append({"upload_id": "UP-2", "created_at": "2026-10-13T09:00:00-04:00",
                          "items": [{"job_id": "ME-2", "psx": f"{transect}.psx", "state": "uploaded" if good else "uploading",
                                     "shelf_path": shelf, "finished_at": "2026-10-13T09:30:00",
                                     "verify": {"passed": True, "mode": "strict", "checked_at": "x"}}]})
    world.nas[shelf] = {f"{transect}.psx": (5, 1_791_000_000)}
    world.projects[(shelf, f"{transect}.psx")] = (files, lambda: (5, PSX_MTIME_NS))
    world.nas[f"{shelf}/frames"] = {"f1.jpg": (4, wg_stamp())}
    return path


def wg_stamp() -> int:
    """The modification time the fake frames carry (before the fake deposit time)."""
    from test_workbench_gates import FRAME_STAMP
    return int(FRAME_STAMP)


class RemovalSwitchedOff(unittest.TestCase):
    """The script as shipped only checks: --yes is refused before anything is read or removed."""

    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)

    def test_removal_is_off_as_shipped(self):
        self.assertIs(script.CLEARING_ENABLED, False)

    def test_yes_is_refused_with_a_sentence_and_nothing_is_removed(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            script.parse_args([self.w.folder, "--yes", "--initials", "LO"])
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("switched off", err.getvalue())
        self.assertTrue(os.path.isdir(self.w.folder))
        self.assertEqual(self.w.log, [])

    def test_the_dry_run_still_answers(self):
        args = script.parse_args([self.w.folder])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = script.run(args, self.w.deps)
        self.assertEqual(code, 0)
        self.assertIn("Dry run: nothing was removed.", out.getvalue())
        self.assertTrue(os.path.isdir(self.w.folder))


class Cli(unittest.TestCase):
    """The command line with removal switched on, so the clear path keeps its tests for the day it is."""

    def setUp(self):
        self.w = World()
        self.addCleanup(self.w.close)
        switch = mock.patch.object(script, "CLEARING_ENABLED", True)
        switch.start()
        self.addCleanup(switch.stop)

    def run_cli(self, argv, deps=None):
        args = script.parse_args(argv)
        out = io.StringIO()
        self.built = 0

        def make_deps():
            self.built += 1
            return deps or self.w.deps()

        with contextlib.redirect_stdout(out):
            code = script.run(args, make_deps)
        return code, out.getvalue()

    def test_dry_run_removes_nothing(self):
        code, out = self.run_cli([self.w.folder])
        self.assertEqual(code, 0)
        self.assertTrue(os.path.isdir(self.w.folder))
        self.assertEqual(self.w.log, [])
        self.assertIn("PASSES, can be cleared", out)
        self.assertIn("Step 1 complete: 1 of 1 folders pass", out)
        self.assertIn("Dry run: nothing was removed.", out)
        self.assertIn("Frames evidence: the deposit checksum plus name, size and time", out)
        self.assertIn("[ok] In a finished batch:", out)
        self.assertIn("[ok] Frames match the Shelf:", out)

    def test_batch_id_expands_to_every_transect_folder(self):
        second_folder(self.w)
        code, out = self.run_cli([BATCH])
        self.assertIn("Step 1 complete: 2 of 2 folders pass", out)

    def test_unknown_batch_id_exits_with_a_sentence(self):
        with self.assertRaises(SystemExit) as ctx:
            self.run_cli(["batch_20200101-000000"])
        self.assertIn("holds no transect folder", str(ctx.exception))

    def test_yes_without_initials_is_refused(self):
        for argv in ([self.w.folder, "--yes"], [self.w.folder, "--yes", "--initials", "x"],
                     [self.w.folder, "--yes", "--initials", "LONGER"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                script.parse_args(argv)
            self.assertEqual(ctx.exception.code, 2)
        self.assertTrue(os.path.isdir(self.w.folder))

    def test_initials_are_upper_cased(self):
        self.assertEqual(script.parse_args([self.w.folder, "--yes", "--initials", " lo "]).initials, "LO")

    def test_yes_removes_only_passing_folders_and_logs_one_row_each(self):
        bad = second_folder(self.w, "SHR_T2_3D", good=False)
        code, out = self.run_cli([BATCH, "--yes", "--initials", "LO"])
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(self.w.folder))
        self.assertTrue(os.path.isdir(bad))
        self.assertEqual(len(self.w.log), 1)
        self.assertEqual(self.w.log[0]["source_uri"], self.w.folder)
        self.assertIn("[NO] Edit uploaded and verified:", out)
        self.assertIn("Step 1 complete: 1 of 2 folders pass", out)
        self.assertIn(f"Removed {self.w.folder}", out)
        self.assertIn("Step 2 complete: 0.0 GB freed, 0 removals failed.", out)

    def test_failed_check_prints_only_the_checks_that_ran(self):
        self.w.sizes[VIDEO] = 0
        _code, out = self.run_cli([self.w.folder])
        self.assertIn("KEPT", out)
        self.assertIn("[NO] Footage on the NAS:", out)
        self.assertNotIn("Frames match the Shelf", out)

    def test_check_failing_on_the_second_pass_keeps_the_folder(self):
        deps = self.w.deps()
        real_check = wg.check_folder
        wg_self = wg

        def flip(path, d, progress=None, cancel=None):
            verdict = real_check(path, d, progress, cancel)
            self.w.live = True  # a run starts holding the lock after the first pass
            return verdict

        wg_self.check_folder = flip
        self.addCleanup(setattr, wg_self, "check_folder", real_check)
        code, out = self.run_cli([self.w.folder, "--yes", "--initials", "LO"], deps)
        self.assertEqual(code, 0)
        self.assertTrue(os.path.isdir(self.w.folder))
        self.assertEqual(self.w.log, [])
        self.assertIn("Kept", out)
        self.assertIn("second pass", out)

    def test_removal_failure_exits_one(self):
        deps = self.w.deps()

        def boom(_p):
            raise OSError("disk says no")

        deps.rmtree = boom
        code, out = self.run_cli([self.w.folder, "--yes", "--initials", "LO"], deps)
        self.assertEqual(code, 1)
        self.assertIn("1 removals failed", out)
        self.assertTrue(os.path.isdir(self.w.folder))

    def test_path_outside_the_workbench_is_kept_with_a_sentence(self):
        _code, out = self.run_cli(["/etc"])
        self.assertIn("KEPT", out)
        self.assertIn("[NO] In a finished batch:", out)

    def test_fresh_flag_is_wired_to_real_deps(self):
        src = (HERE.parent / "scripts" / "clear_finished_workbench.py").read_text(encoding="utf-8")
        self.assertIn("wg.real_deps(parsed.fresh_checksum)", src)


    def test_each_folder_is_checked_then_cleared_before_the_next_with_fresh_deps(self):
        second_folder(self.w, "SHR_T2_3D")
        events = []
        real_check, real_clear = wg.check_folder, wg.clear_folder

        def check(path, d, *a, **k):
            events.append(("check", os.path.basename(path), self.built))
            return real_check(path, d, *a, **k)

        def clear(verdict, d, initials):
            events.append(("clear", os.path.basename(verdict["path"]), self.built))
            return real_clear(verdict, d, initials)

        wg.check_folder, wg.clear_folder = check, clear
        self.addCleanup(setattr, wg, "check_folder", real_check)
        self.addCleanup(setattr, wg, "clear_folder", real_clear)
        code, _out = self.run_cli([BATCH, "--yes", "--initials", "LO"])
        self.assertEqual(code, 0)
        self.assertEqual([(a, b) for a, b, _n in events],
                         [("check", "BPT_T1_3D"), ("clear", "BPT_T1_3D"), ("check", "SHR_T2_3D"), ("clear", "SHR_T2_3D")])
        built = [n for _a, _b, n in events]
        self.assertEqual(built, sorted(set(built)), "deps were built anew before every check and every clear")
        self.assertEqual(len(self.w.log), 2)

    def test_summary_names_the_frames_evidence(self):
        _code, out = self.run_cli([self.w.folder])
        self.assertIn("deposit checksum plus name, size and time", out)
        _code, out = self.run_cli([self.w.folder, "--fresh-checksum"])
        self.assertIn("Frames evidence: a fresh checksum that reread every frame on both sides", out)

    def test_a_folder_that_fails_is_not_cleared_and_the_next_still_is(self):
        bad = second_folder(self.w, "AAA_T1_3D", good=False)
        _code, out = self.run_cli([BATCH, "--yes", "--initials", "LO"])
        self.assertTrue(os.path.isdir(bad))
        self.assertFalse(os.path.exists(self.w.folder))

    def test_partial_removal_exits_one_and_logs_a_partial_row(self):
        deps = self.w.deps()
        deps.rmtree = lambda _p: (_ for _ in ()).throw(OSError("disk says no"))
        code, out = self.run_cli([self.w.folder, "--yes", "--initials", "LO"], deps)
        self.assertEqual(code, 1)
        self.assertEqual([r["status"] for r in self.w.log], ["partial"])


if __name__ == "__main__":
    unittest.main()
