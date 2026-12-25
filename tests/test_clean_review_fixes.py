#!/usr/bin/env python3
"""
Module: tests/test_clean_review_fixes.py
Purpose: The five defects the independent review of the cleaners on the new
         places found, each pinned by the scenario that showed it:
         D1, a local build may go only when the copies index line is the one
         this turn wrote (same batch, turn, transect, season set and copy id),
         the turn is done with its own deposit check passed, its batch is not
         running, and the listing still matches, all read again at the click;
         D2, one batch record that cannot be read leaves its own folders alone
         and every other folder is judged; D3, a turn added after the batch
         started is cleaned once it is proven; D4, no refusal sentence carries
         a doubled article or an unfilled placeholder; D5, the Clean pane's
         lines are in the body face and a folder name wraps. Old-layout builds
         keep their rule unchanged.
Inputs:  made-up places, records and folders in a temporary folder
         (tests/places_fixture.py); the route harness of tests/test_views.py.
Outputs: unittest results; every temporary folder is removed in tearDown.

Run from the clone root:
    /usr/bin/python3 -m unittest tests.test_clean_review_fixes -v
"""
from __future__ import annotations

import ast
import copy
import os
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
CLONE = HERE.parent
sys.path.insert(0, str(CLONE))
sys.path.insert(0, str(HERE))

from voyagertools import clean_workbench as cw  # noqa: E402
from voyagertools import rewind  # noqa: E402
from voyagertools import rewind_voyager2  # noqa: E402
from voyagertools import workbench_gates as wg  # noqa: E402
import places_fixture as pf  # noqa: E402
import test_views_new_places as tvn  # noqa: E402  (the route harness; its classes are not collected from here)
from voyagertools import views  # noqa: E402

DOUBLED_ARTICLE = re.compile(r"\b(a|an|the)\s+(a|an|the)\b", re.IGNORECASE)
PLACEHOLDER = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*(?:![rsa])?(?::[^{}]*)?\}")
EARLIER_BATCH = "batch_20261224-070012"
REGISTRY = SimpleNamespace(MANUAL_EDIT_STATUS_COLUMN="manual_edit_status", ME_DONE="done", ME_BLANK="",
                           MANUAL_EDIT_IN_FLIGHT=("editing", "review", "upload"),
                           manual_edit_reset_allowed=lambda *_a: True)
SENTENCE_MODULES = ("clean_workbench.py", "clean_voyager2_stage.py", "clean_manual_edit.py", "rewind.py",
                    "rewind_voyager2.py", "workbench_gates.py")
SEEN_SENTENCES: list[str] = []


def snap(**entries):
    """A snapshot from name=size pairs ("__" stands for "/")."""
    return {name.replace("__", "/"): {"kind": "f", "size": size} for name, size in entries.items()}


def not_live(_row):
    """No process holds any folder."""
    return False


def sentence_faults(text: str) -> list[str]:
    """What is wrong with one sentence a person reads: a doubled article, a placeholder left unfilled."""
    faults = []
    if DOUBLED_ARTICLE.search(text):
        faults.append(f"doubled article in {text!r}")
    if PLACEHOLDER.search(text):
        faults.append(f"unfilled placeholder in {text!r}")
    return faults


def remember(text: str) -> str:
    """Check one sentence a person reads at the moment it is written, and keep it for the sentence tests."""
    SEEN_SENTENCES.append(str(text))
    faults = sentence_faults(str(text))
    if faults:
        raise AssertionError("; ".join(faults))
    return text


class Base(unittest.TestCase):
    """One proven build on the new places (tests/places_fixture.py) and the cleaner's two entry points."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vt-rf-")
        self.b = pf.NewBuild(self.tmp)
        self.removed = []
        self.same = snap(frames__f1=10)

    def tearDown(self):
        self.b.restore_env()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def plan(self, batches=None, copies=None):
        """plan_new_builds over the fixture, every sentence remembered."""
        found = cw.plan_new_builds(self.b.layout, self.b.settings, [self.b.batch] if batches is None else batches,
                                   self.b.copies if copies is None else copies, lambda _p: self.same,
                                   lambda _p: self.same, not_live)
        for folder in found["folders"]:
            remember(folder["detail"])
        for problem in found["problems"]:
            remember(problem)
        return found

    def delete(self, path=None, batches=None, copies=None):
        """delete_new_build over the fixture; the remover only records."""
        return cw.delete_new_build(path or self.b.folder, self.b.layout, self.b.settings,
                                   [self.b.batch] if batches is None else batches,
                                   self.b.copies if copies is None else copies, lambda _p: self.same,
                                   lambda _p: self.same, not_live, self.removed.append)

    def assert_never_offered(self, needle: str, batches=None, copies=None):
        """The fixture's folder is listed, not deletable, the detail names `needle`, and the click removes nothing."""
        found = self.plan(batches, copies)
        [folder] = [f for f in found["folders"] if f["path"] == self.b.folder]
        self.assertFalse(folder["deletable"], folder)
        self.assertIn(needle, folder["detail"])
        with self.assertRaises(cw.NewPlacesRefused) as caught:
            self.delete(batches=batches, copies=copies)
        remember(str(caught.exception))
        self.assertIn(needle, str(caught.exception))
        self.assertEqual(self.removed, [])

    def turn_added(self, transect="MRS_T1", turn_id=2):
        """A second Voyager 1 turn of the fixture's batch for `transect`, proven, with its folder and line."""
        site, number = transect.split("_")
        stage = self.b.layout.local_stage_folder(self.b.settings, "voyager1", self.b.batch_folder, transect).path
        folder = os.path.join(stage, transect + "_3D")
        os.makedirs(os.path.join(folder, "frames"), exist_ok=True)
        Path(folder, "frames", "f1.tiff").write_bytes(b"x" * 10)
        project = self.b.layout.working_project_folder(self.b.place, transect)
        ids = [f"{transect}_2025ann"]
        copy_id = f"C20261225-100000-{turn_id}"
        turn = {"id": turn_id, "type": "tcrmp3d", "phase": 1, "status": "done", "transect_folder": transect,
                "X": stage, "select": {"ids": ids}, "deposit_place": self.b.place.name,
                "shelf": {transect + "_3D": project.path}, "season_set": "2025ann", "copy_ids": [copy_id],
                "verify": {"deposit": {"passed": True, "per_folder": {transect + "_3D": {"passed": True}}}},
                "deposit_set": [{"transect": transect, "processing_location": folder, "readable_ids": ids}]}
        line = {"copy_id": copy_id, "what": "working", "status": "current", "site": site, "transect": number,
                "place": self.b.place.name, "relative_path": project.relative, "check_state": "matched",
                "season_set": "2025ann", "note": f"deposited by batch {pf.BATCH_ID} turn {turn_id}"}
        self.b.batch["turns"].append(turn)
        self.b.copies.append(line)
        return turn, folder


class LineBelongsToThisTurn(Base):
    """D1 (a): the copies index line must be the one this turn wrote at its deposit."""

    def test_the_proven_fixture_is_offered_and_removed(self):
        [folder] = self.plan()["folders"]
        self.assertTrue(folder["deletable"], folder)
        self.delete()
        self.assertEqual(self.removed, [self.b.folder])

    def test_index_line_of_an_earlier_batch_never_cleans_this_turn(self):
        self.b.line["note"] = f"deposited by batch {EARLIER_BATCH} turn 3"
        self.assert_never_offered(EARLIER_BATCH)

    def test_index_line_of_another_turn_of_this_batch_never_cleans_this_turn(self):
        self.b.line["note"] = f"deposited by batch {pf.BATCH_ID} turn 7"
        self.assert_never_offered("turn 7")

    def test_index_line_of_another_season_set_never_cleans_this_turn(self):
        self.b.line["season_set"] = "2023ann"
        self.assert_never_offered("2023ann")

    def test_index_line_whose_copy_id_this_turn_never_recorded_never_cleans(self):
        self.b.turn["copy_ids"] = ["C20261224-070000-4"]
        self.assert_never_offered(pf.COPY_ID)

    def test_index_line_of_another_transect_is_not_this_turns(self):
        self.b.line["transect"] = "T3"
        found = self.plan()
        [folder] = found["folders"]
        self.assertFalse(folder["deletable"])
        with self.assertRaises(cw.NewPlacesRefused):
            self.delete()
        self.assertEqual(self.removed, [])

    def test_a_turn_record_missing_a_field_is_not_proven(self):
        for field in ("copy_ids", "season_set", "shelf", "verify", "status"):
            with self.subTest(field=field):
                saved = self.b.turn.pop(field)
                try:
                    [folder] = [f for f in self.plan()["folders"] if f["path"] == self.b.folder] or [None]
                    if folder is not None:
                        self.assertFalse(folder["deletable"], folder)
                    with self.assertRaises(cw.NewPlacesRefused):
                        self.delete()
                    self.assertEqual(self.removed, [])
                finally:
                    self.b.turn[field] = saved

    def test_a_line_missing_its_note_or_season_set_is_not_proven(self):
        for field in ("note", "season_set", "copy_id"):
            with self.subTest(field=field):
                saved = self.b.line.pop(field)
                try:
                    [folder] = self.plan()["folders"]
                    self.assertFalse(folder["deletable"], folder)
                    with self.assertRaises(cw.NewPlacesRefused):
                        self.delete()
                    self.assertEqual(self.removed, [])
                finally:
                    self.b.line[field] = saved

    def test_another_turn_that_deposited_into_the_same_working_copy_refuses(self):
        later = copy.deepcopy(self.b.batch)
        name = self.b.layout.batch_folder_name(datetime(2026, 12, 26, 8, 0), [("SCP", "T2")], pf.TOKENS, "LO")
        stage = self.b.layout.local_stage_folder(self.b.settings, "voyager1", name, pf.TRANSECT).path
        later.update(batch_id="batch_20261226-080012", batch_folder=name)
        later["turns"][0].update(copy_ids=[], season_set="2025ann", status="paused", X=stage)
        self.assert_never_offered("batch_20261226-080012", batches=[self.b.batch, later])

    def test_reviewers_probe_is_never_offered(self):
        """The review's probe: turn paused, its check failed, no copy id, the line of another batch and season."""
        self.b.batch["status"] = "running"
        self.b.turn.update(status="paused", copy_ids=[])
        self.b.turn["verify"]["deposit"].update(passed=False)
        self.b.turn["verify"]["deposit"]["per_folder"]["SCP_T2_3D"]["passed"] = False
        self.b.line.update(note=f"deposited by batch {EARLIER_BATCH} turn 1", season_set="2023ann")
        [folder] = self.plan()["folders"]
        self.assertFalse(folder["deletable"])
        with self.assertRaises(cw.NewPlacesRefused):
            self.delete()
        self.assertEqual(self.removed, [])


class TurnAndBatchSettled(Base):
    """D1 (b) and (c): the turn is done with its own deposit check passed, and its batch is not running."""

    def test_paused_turn_with_failed_check_is_never_offered(self):
        self.b.turn["status"] = "paused"
        self.b.turn["verify"]["deposit"]["passed"] = False
        self.assert_never_offered("paused")

    def test_every_unfinished_turn_status_is_never_offered(self):
        for status in ("pending", "running", "paused", "releasing", "failed", "stopped", "flushed", "scrapped",
                       "awaiting_approval", "", None, 3):
            with self.subTest(status=status):
                self.b.turn["status"] = status
                [folder] = self.plan()["folders"]
                self.assertFalse(folder["deletable"], folder)
                with self.assertRaises(cw.NewPlacesRefused):
                    self.delete()
                self.assertEqual(self.removed, [])

    def test_done_turn_whose_deposit_check_failed_is_never_offered(self):
        self.b.turn["verify"]["deposit"]["per_folder"]["SCP_T2_3D"]["passed"] = False
        self.assert_never_offered("check")

    def test_done_turn_whose_check_names_another_folder_is_never_offered(self):
        self.b.turn["verify"]["deposit"]["per_folder"] = {"MRS_T1_3D": {"passed": True}}
        self.assert_never_offered("check")

    def test_check_passed_given_as_text_is_not_a_pass(self):
        self.b.turn["verify"]["deposit"]["passed"] = "true"
        self.assert_never_offered("check")

    def test_running_batch_is_never_cleaned(self):
        self.b.batch["status"] = "running"
        self.assert_never_offered("running")

    def test_batch_with_no_readable_status_is_not_proven(self):
        for status in (None, "", "idle", ["done"]):
            with self.subTest(status=status):
                self.b.batch["status"] = status
                [folder] = self.plan()["folders"]
                self.assertFalse(folder["deletable"], folder)
                with self.assertRaises(cw.NewPlacesRefused):
                    self.delete()
                self.assertEqual(self.removed, [])

    def test_paused_batch_with_another_turn_in_flight_cleans_this_done_turn(self):
        turn, folder = self.turn_added()
        turn["status"] = "paused"
        self.b.batch["status"] = "paused"
        found = {f["path"]: f for f in self.plan()["folders"]}
        self.assertTrue(found[self.b.folder]["deletable"], found[self.b.folder])
        self.assertFalse(found[folder]["deletable"])
        self.delete()
        self.assertEqual(self.removed, [self.b.folder])

    def test_paused_batch_whose_record_has_a_turn_running_is_not_proven(self):
        turn, _folder = self.turn_added()
        turn["status"] = "running"
        self.b.batch["status"] = "paused"
        self.assert_never_offered("running")


class UnreadableBatchRecord(Base):
    """D2: one batch record that cannot be read leaves its folders alone, and every other folder is judged."""

    def bad_record(self, batch_id, initials="LO", transect="SCP_T3"):
        """A batch record on the new places that cannot be read, with its turn's folder on disk."""
        site, number = transect.split("_")
        name = self.b.layout.batch_folder_name(datetime(2026, 12, 24, 9, 0), [(site, number)], ["2023ann"], "LO")
        stage = self.b.layout.local_stage_folder(self.b.settings, "voyager1", name, transect).path
        folder = os.path.join(stage, transect + "_3D")
        os.makedirs(folder, exist_ok=True)
        turn = {"id": 1, "type": "tcrmp3d", "phase": 1, "status": "done", "transect_folder": transect, "X": stage,
                "select": {"ids": [f"{transect}_2023ann"]}}
        record = {"batch_id": batch_id, "lane": "voyager1", "layout_version": 2, "initials": initials,
                  "batch_folder": name, "status": "done", "turns": [turn]}
        return record, folder

    def test_unreadable_batch_record_leaves_its_folders_alone_and_others_judged(self):
        cases = {"an impossible date in its id": ("batch_20261399-250000", "LO"),
                 "lower-case initials": ("batch_20261224-090000", "lo"),
                 "initials that are not text": ("batch_20261224-090000", 7)}
        for why, (batch_id, initials) in cases.items():
            with self.subTest(why=why):
                bad, bad_folder = self.bad_record(batch_id, initials)
                found = self.plan(batches=[bad, self.b.batch])
                by_path = {f["path"]: f for f in found["folders"]}
                self.assertTrue(by_path[self.b.folder]["deletable"], by_path[self.b.folder])
                self.assertEqual(by_path[bad_folder]["status"], cw.STATUS_UNREADABLE)
                self.assertFalse(by_path[bad_folder]["deletable"])
                self.assertIn(batch_id, by_path[bad_folder]["detail"])
                self.assertEqual(found["problems"], [])    # named once, on its folder's row
                with self.assertRaises(cw.NewPlacesRefused):
                    self.delete(bad_folder, batches=[bad, self.b.batch])
                self.assertEqual(self.removed, [])
                self.delete(batches=[bad, self.b.batch])
                self.assertEqual(self.removed, [self.b.folder])
                self.removed.clear()

    def test_a_folder_an_unreadable_record_also_claims_is_never_offered(self):
        bad, _bad_folder = self.bad_record("batch_20261399-250000")
        bad["turns"][0].update(transect_folder=pf.TRANSECT, X=self.b.turn["X"])
        self.assert_never_offered("batch_20261399-250000", batches=[bad, self.b.batch])

    def test_unreadable_record_with_no_folder_on_disk_gives_one_problem_line(self):
        bad, bad_folder = self.bad_record("batch_20261399-250000")
        shutil.rmtree(bad_folder)
        found = self.plan(batches=[bad, self.b.batch])
        self.assertEqual([f["path"] for f in found["folders"]], [self.b.folder])
        self.assertEqual(len(found["problems"]), 1, found["problems"])
        self.assertIn("batch_20261399-250000", found["problems"][0])

    def test_an_unreadable_layout_value_leaves_its_folders_alone(self):
        bad, bad_folder = self.bad_record("batch_20261224-090000")
        bad["layout_version"] = "two"
        found = self.plan(batches=[bad, self.b.batch])
        by_path = {f["path"]: f for f in found["folders"]}
        self.assertTrue(by_path[self.b.folder]["deletable"])
        self.assertEqual(by_path[bad_folder]["status"], cw.STATUS_UNREADABLE)
        self.assertIn("layout_version 'two'", by_path[bad_folder]["detail"])

    def test_unreadable_batch_record_does_not_stop_the_gates_list(self):
        bad, _bad_folder = self.bad_record("batch_20261399-250000")
        deps = wg.Deps(workbench_root=os.path.join(self.tmp, "rip", "driver_staging"), excluded_roots={},
                       nas_host="storage-host", source_roots=[], running_batch="", rows=[], jobs=[], uploads=[],
                       load_batch=lambda _bid: {}, nas_listing=lambda _p: {}, nas_sizes=lambda _p: {},
                       nas_project=lambda *_a: None, is_live=not_live, processes_inside=lambda _p: ([], 0),
                       layout=self.b.layout, places=self.b.settings,
                       list_batch_records=lambda: [bad, self.b.batch], copies=self.b.copies)
        listed = wg.list_batches(deps)
        self.assertEqual([b["batch_id"] for b in listed], [pf.BATCH_ID])


class TurnAddedAfterStart(Base):
    """D3: the batch folder is named from the turns at Start; a turn added later is judged turn by turn."""

    def test_turn_added_after_start_is_cleaned_when_proven(self):
        _turn, added = self.turn_added()
        found = {f["path"]: f for f in self.plan()["folders"]}
        self.assertTrue(found[self.b.folder]["deletable"], found[self.b.folder])
        self.assertTrue(found[added]["deletable"], found[added])
        self.delete()
        self.delete(added)
        self.assertEqual(self.removed, [self.b.folder, added])

    def test_turn_added_after_start_waits_until_it_is_proven(self):
        turn, added = self.turn_added()
        turn["status"] = "pending"
        found = {f["path"]: f for f in self.plan()["folders"]}
        self.assertTrue(found[self.b.folder]["deletable"])
        self.assertFalse(found[added]["deletable"])

    def test_a_name_made_from_a_later_turn_alone_is_refused(self):
        self.turn_added()
        self.b.batch["batch_folder"] = self.b.layout.batch_folder_name(pf.STARTED, [("MRS", "T1")], ["2025ann"], "LO")
        found = self.plan()
        self.assertTrue(found["folders"])
        self.assertTrue(all(not f["deletable"] for f in found["folders"]))


class OldLayoutUnchanged(unittest.TestCase):
    """A build on the old places keeps its rule: registry rows on the Shelf and a matching Shelf copy, nothing else."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="vt-rf-old-")
        self.folder = os.path.join(self.root, "batch_20261101-010101", "turn001", "MRS_T1_3D")
        os.makedirs(self.folder)
        Path(self.folder, "a").write_bytes(b"x")
        self.shelf = "/volume90/OLD_SHELF_TEST/driver_deposits/run1/MRS_T1_3D"
        self.rows = [{"readable_id": "MRS_T1_2024ann", "processing_location": f"storage-host:{self.shelf}"}]

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_old_layout_build_keeps_its_rule_unchanged(self):
        same = snap(a=1)
        result = cw.plan([self.root], self.rows, lambda _p: same, lambda _p: same, not_live)
        [folder] = result["folders"]
        self.assertEqual((folder["status"], folder["shelf_path"], folder["deletable"]),
                         (cw.STATUS_IDENTICAL, self.shelf, True))
        removed = []
        out = cw.delete_folder(self.folder, [self.root], not_live, removed.append)
        self.assertEqual(removed, [self.folder])
        self.assertEqual(out["deleted"], self.folder)


class UnsafeCellSentence(Base):
    """D4: a registry cell the path library cannot read safely gets its own sentence in every tool."""

    UNSAFE = "relative/BPT_T1_3D"

    def test_unsafe_cell_gets_its_own_sentence_in_the_cleaner(self):
        test = cw.store_path_test(self.b.layout, self.b.settings)
        text = remember(cw.rows_on_new_places([{"readable_id": "BPT_T1_2023ann", "processing_location": self.UNSAFE}],
                                              test))
        self.assertIn(self.UNSAFE, text)
        self.assertNotIn("the a store", text)
        self.assertIn("cannot be read safely", text)

    def test_unsafe_cell_gets_its_own_sentence_in_the_rewind(self):
        test = cw.store_path_test(self.b.layout, self.b.settings)
        row = {"readable_id": "BPT_T1_2023ann", "processing_location": self.UNSAFE}
        text = remember(rewind.refusal(row, rewind.TARGET_BEFORE_STEP1, not_live, registry_mod=REGISTRY,
                                       is_new_store=test))
        self.assertIn(self.UNSAFE, text)
        self.assertNotIn("the a store", text)
        self.assertIn("cannot be read safely", text)

    def test_unsafe_cell_gets_its_own_sentence_in_the_rewind_before_voyager2(self):
        test = cw.store_path_test(self.b.layout, self.b.settings)
        with self.assertRaises(rewind_voyager2.Voyager2Refused) as caught:
            rewind_voyager2._shelf_folder([("BPT_T1_2023ann", self.UNSAFE)], "BPT_T1", "storage-host",
                                          "/volume90/OLD_SHELF_TEST", is_new_store=test)
        text = remember(str(caught.exception))
        self.assertIn(self.UNSAFE, text)
        self.assertNotIn("the a store", text)
        self.assertIn("cannot be read safely", text)


def _docstrings(tree: ast.AST) -> set:
    """The ids of the docstring nodes of a module, its classes and its functions."""
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    return docstrings


def _fstring_parts(tree: ast.AST) -> set:
    """The ids of the literal parts of every f-string (their braces are written on purpose, as "{{" and "}}")."""
    return {id(v) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for v in node.values}


def _literal_texts(tree: ast.AST):
    """(line, text, kind) of every string a module builds outside docstrings; an f-string's fields read as "X"."""
    docstrings = _docstrings(tree)
    inside_fstring = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            inside_fstring.update(id(v) for v in node.values)
            text = "".join(v.value if isinstance(v, ast.Constant) else "X" for v in node.values)
            yield node.lineno, text, "f"
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings \
                and id(node) not in inside_fstring:
            yield node.lineno, node.value, "plain"


def _formatted_receivers(tree: ast.AST) -> set:
    """Names and literals that are the receiver of a .format(...) call, and module constants so used."""
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
            target = node.func.value
            if isinstance(target, ast.Name):
                out.add(target.id)
            elif isinstance(target, ast.Attribute):
                out.add(target.attr)
            elif isinstance(target, ast.Constant):
                out.add(id(target))
    return out


def _module_templates(tree: ast.AST) -> dict:
    """{constant name: text} of every module-level string constant that holds a placeholder."""
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                value = ast.literal_eval(node.value)
            except ValueError:
                continue
            if isinstance(value, str) and PLACEHOLDER.search(value):
                out[node.targets[0].id] = value
    return out


class RefusalSentences(unittest.TestCase):
    """D4: no sentence these tools write has a doubled article or a placeholder left unfilled."""

    def test_no_refusal_sentence_has_a_doubled_article(self):
        found = []
        for name in SENTENCE_MODULES:
            tree = ast.parse((CLONE / "voyagertools" / name).read_text(encoding="utf-8"))
            for line, text, _kind in _literal_texts(tree):
                filled = PLACEHOLDER.sub("X", text)
                if DOUBLED_ARTICLE.search(filled):
                    found.append(f"{name}:{line}: {text!r}")
        self.assertEqual(found, [])

    def test_no_sentence_builder_falls_back_to_a_bare_article(self):
        """A bare "a", "an" or "the" given as a value reads "in the a store" once it is placed in a sentence."""
        found = []
        for name in SENTENCE_MODULES:
            tree = ast.parse((CLONE / "voyagertools" / name).read_text(encoding="utf-8"))
            parts = _fstring_parts(tree)
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in parts \
                        and node.value.strip().lower() in ("a", "an", "the"):
                    found.append(f"{name}:{node.lineno}: the bare article {node.value!r} is a value")
        self.assertEqual(found, [])

    def test_every_sentence_these_tests_saw_is_clean(self):
        found = [fault for text in SEEN_SENTENCES for fault in sentence_faults(text)]
        self.assertEqual(found, [])

    def test_no_refusal_sentence_leaves_a_placeholder_unfilled(self):
        found = []
        for name in SENTENCE_MODULES:
            tree = ast.parse((CLONE / "voyagertools" / name).read_text(encoding="utf-8"))
            formatted = _formatted_receivers(tree)
            templates = _module_templates(tree)
            for constant in templates:
                if constant not in formatted:
                    found.append(f"{name}: {constant} holds a placeholder and is never formatted")
            template_texts = set(templates.values())
            docstrings = _docstrings(tree) | _fstring_parts(tree)
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and PLACEHOLDER.search(node.value) \
                        and node.value not in template_texts and id(node) not in formatted \
                        and id(node) not in docstrings \
                        and not node.value.startswith(("{", "%")) and " " in node.value:
                    found.append(f"{name}:{node.lineno}: {node.value!r} is a sentence with an unfilled placeholder")
        self.assertEqual(found, [])


class ReadAtTheClick(tvn.NewPlacesCase):
    """D1: the click reads the batch record, the copies index and the listing again, through the routes."""

    def test_click_reads_everything_again(self):
        [folder] = self.scan()["new_places"]["folders"]
        self.assertTrue(folder["deletable"], folder)
        changes = {
            "the turn paused": lambda b, c: b["turns"][0].update(status="paused"),
            "its deposit check failed": lambda b, c: b["turns"][0]["verify"]["deposit"].update(passed=False),
            "the batch running": lambda b, c: b.update(status="running"),
            "the line of an earlier batch": lambda b, c: c[0].update(note=f"deposited by batch {EARLIER_BATCH} turn 1"),
            "the line of another season": lambda b, c: c[0].update(season_set="2023ann"),
            "a copy id the turn never recorded": lambda b, c: b["turns"][0].update(copy_ids=[]),
            "the line no longer matched": lambda b, c: c[0].update(check_state="mismatch"),
        }
        for why, change in changes.items():
            with self.subTest(why=why):
                batch, copies = copy.deepcopy(self.build.batch), copy.deepcopy(self.build.copies)
                change(batch, copies)
                views.deps.batch_records = lambda batch=batch: [batch]
                views.deps.working_copies = lambda copies=copies: list(copies)
                r = self.delete(self.build.folder)
                self.assertEqual(r.status_code, 409, r.get_json())
                remember(r.get_json()["error"])
                self.assertTrue(os.path.isdir(self.build.folder))
        views.deps.batch_records = lambda: [self.build.batch]
        views.deps.working_copies = lambda: list(self.build.copies)
        self.remote[self.build.working] = {"other": {"kind": "f", "size": 1}}
        r = self.delete(self.build.folder)
        self.assertEqual(r.status_code, 409)
        self.assertTrue(os.path.isdir(self.build.folder))

    def test_scan_answers_with_an_unreadable_batch_record_beside_a_good_one(self):
        layout, settings = self.build.layout, self.build.settings
        name = layout.batch_folder_name(datetime(2026, 12, 24, 9, 0), [("SCP", "T3")], ["2023ann"], "LO")
        stage = layout.local_stage_folder(settings, "voyager1", name, "SCP_T3").path
        os.makedirs(os.path.join(stage, "SCP_T3_3D"))
        bad = {"batch_id": "batch_20261399-250000", "lane": "voyager1", "layout_version": 2, "initials": "LO",
               "batch_folder": name, "status": "done",
               "turns": [{"id": 1, "type": "tcrmp3d", "phase": 1, "status": "done", "transect_folder": "SCP_T3",
                          "X": stage, "select": {"ids": ["SCP_T3_2023ann"]}}]}
        views.deps.batch_records = lambda: [bad, self.build.batch]
        found = self.scan()["new_places"]
        good = [f for f in found["folders"] if f["path"] == self.build.folder]
        self.assertTrue(good and good[0]["deletable"], found)
        [left] = [f for f in found["folders"] if f["status"] == cw.STATUS_UNREADABLE]
        self.assertFalse(left["deletable"])
        self.assertIn("batch_20261399-250000", left["detail"])
        r = self.delete(self.build.folder)
        self.assertEqual(r.status_code, 200, r.get_json())


class CleanPaneStyles(unittest.TestCase):
    """D5: the Clean pane's sentences and counts are in the body face, and a folder name wraps whole."""

    def setUp(self):
        text = (CLONE / "static" / "voyager_tools.css").read_text(encoding="utf-8")
        self.css = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)

    def rule(self, selector: str) -> str:
        """The declarations of the one rule whose selector list holds `selector`."""
        for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", self.css):
            selectors = [s.strip() for s in match.group(1).split(",")]
            if selector in selectors:
                return match.group(2)
        self.fail(f"no rule for {selector}")

    def test_clean_pane_lines_are_in_the_body_face(self):
        for selector in (".voyager-tools #vt-workbench .row-state", ".voyager-tools #vt-workbench .row-meta",
                         ".voyager-tools #vt-workbench .count"):
            with self.subTest(selector=selector):
                self.assertIn("font-family: var(--font-body", self.rule(selector))

    def test_clean_pane_folder_name_wraps_whole(self):
        body = self.rule(".voyager-tools #vt-workbench .row-name")
        self.assertIn("white-space: normal", body)
        self.assertIn("overflow-wrap: anywhere", body)
        self.assertIn("text-overflow: clip", body)


if __name__ == "__main__":
    unittest.main()
