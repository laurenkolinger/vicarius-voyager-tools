"""
Module: tests/test_params_save_safety.py
Purpose: Proves that a parameter save never writes a file that does not parse
         and never leaves the parameter checkout changed when it fails. A
         value holding a line break or another control character is refused
         with a sentence naming the setting before anything is written; every
         other text value, however awkward for YAML, is written so that
         yaml.safe_load (the reader 3D_phase2 src/params.py uses) returns it
         unchanged; and a save that fails half way, or whose rendered text
         would not parse, leaves `git status --porcelain` empty.
Inputs:  a seeded temporary checkout under the system temporary folder,
         committed with real git and a throwaway identity.
Outputs: nothing kept; every temporary folder is removed and its removal
         asserted.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from voyagertools import paramsstore as ps  # noqa: E402
from test_paramsstore import FIXED_NOW, seed_checkout, _git_setup  # noqa: E402

CONTROL_VALUES = {
    "a line break": "first line\nsecond line",
    "a trailing line break": "/usr/bin/python3\n",
    "a carriage return": "first\rsecond",
    "a tab": "left\tright",
    "a NUL": "before\x00after",
    "an escape": "before\x1bafter",
    "a delete": "before\x7fafter",
    "a YAML line separator": "before\u2028after",
    "a next-line character": "before\x85after",
}

AWKWARD_VALUES = {
    "quotes": 'a "double" and a \'single\' quote',
    "a colon and a space": "key: value",
    "a leading dash": "- not a list item",
    "a YAML tag": "!!python/object/apply:os.system ['true']",
    "a local tag": "!tag value",
    "a hash": "before # after",
    "braces and brackets": "{site} [and {season}]",
    "a leading space": " leading space",
    "a number in text": "1e3",
    "a yes word": "yes",
    "ten thousand characters": "x" * 10_000,
}


def status(root: Path) -> str:
    """The checkout's `git status --porcelain` text."""
    return subprocess.run(["git", "status", "--porcelain"], cwd=str(root), check=True,
                          capture_output=True, text=True).stdout


class _GitCheckoutCase(unittest.TestCase):
    """A seeded checkout committed with real git, and a store over it."""

    def setUp(self):
        if not shutil.which("git"):
            self.skipTest("git is not installed on this box")
        self.tmp = Path(tempfile.mkdtemp(prefix="voyagerparams_safety_"))
        seed_checkout(self.tmp)
        (self.tmp / ".gitignore").write_text(".store.lock\n", encoding="utf-8")
        _git_setup(self.tmp, "init", "-q")
        _git_setup(self.tmp, "add", "-A")
        _git_setup(self.tmp, "commit", "-q", "-m", "seed")
        self.store = ps.ParamsStore(self.tmp, now=lambda: FIXED_NOW)
        self.assertEqual(status(self.tmp), "")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.assertFalse(self.tmp.exists())

    def notes(self, text: str) -> dict:
        """The default values with project.notes set to text."""
        values = self.store.load("voyager1", "default").values
        values["project"]["notes"] = text
        return values

    def assert_untouched(self):
        """The checkout holds exactly its last commit and nothing is pending."""
        self.assertEqual(status(self.tmp), "")
        self.assertEqual(self.store.pending_paths, [])


class ControlCharacterTests(_GitCheckoutCase):
    """A value holding a control character is refused before any write."""

    def test_validate_values_names_the_setting(self):
        for name, text in CONTROL_VALUES.items():
            with self.subTest(name):
                problems = ps.validate_values("voyager1", self.notes(text))
                self.assertEqual(len(problems), 1)
                self.assertTrue(problems[0].startswith("project.notes "), problems[0])
                self.assertIn("line break or another control character", problems[0])

    def test_a_list_item_with_a_line_break_is_refused(self):
        values = {"voyager2": {"sketchfab": {"tags": ["TCRMP", "coral\nreef"]}}}
        problems = ps.validate_values("voyager2", values)
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("voyager2.sketchfab.tags "), problems[0])

    def test_every_save_kind_is_refused_and_writes_nothing(self):
        for name, text in CONTROL_VALUES.items():
            with self.subTest(name):
                values = self.notes(text)
                with self.assertRaises(ValueError) as caught:
                    self.store.save_branch("voyager1", "default", "notes", "d", "w", values, "LO")
                self.assertIn("project.notes", str(caught.exception))
                with self.assertRaises(ValueError):
                    self.store.save_default("voyager1", values, "d", "LO")
                with self.assertRaises(ValueError):
                    self.store.save_custom("voyager1", "run_1", values, "LO")
                self.assert_untouched()


class AwkwardTextTests(_GitCheckoutCase):
    """Text that is awkward for YAML is written so that it reads back unchanged."""

    def test_patched_body_reads_back_with_safe_load(self):
        for index, (name, text) in enumerate(AWKWARD_VALUES.items()):
            with self.subTest(name):
                saved = self.store.save_branch("voyager1", "default", f"awkward{index}", "d", "w",
                                               self.notes(text), "LO")
                written = self._branch_file(f"awkward{index}").read_text(encoding="utf-8")
                self.assertEqual(yaml.safe_load(written)["project"]["notes"], text)
                self.assertEqual(saved.values["project"]["notes"], text)
                self.assertIn("# overridden at launch", written)

    def test_clean_dump_reads_back_with_safe_load(self):
        for index, (name, text) in enumerate(AWKWARD_VALUES.items()):
            with self.subTest(name):
                values = self.notes(text)
                values["project"]["operator"] = "LO"
                self.store.save_branch("voyager1", "default", f"dump{index}", "d", "w", values, "LO")
                written = self._branch_file(f"dump{index}").read_text(encoding="utf-8")
                self.assertEqual(yaml.safe_load(written)["project"]["notes"], text)

    def _branch_file(self, slug: str) -> Path:
        files = sorted((self.tmp / "voyager1" / "branches" / slug).glob("*.yaml"))
        self.assertEqual(len(files), 1)
        return files[0]


class RenderFallbackTests(unittest.TestCase):
    """The line patcher hands a multi-line string to the clean dump."""

    def test_patch_scalars_gives_up_on_a_line_break(self):
        self.assertIsNone(ps._patch_scalars('notes: "" # kept\n', {"notes": "a\nb"}))
        self.assertIsNone(ps._patch_scalars('notes: "" # kept\n', {"notes": "a\rb"}))

    def test_render_file_writes_a_multi_line_string_that_parses(self):
        base_text = 'project:\n  notes: "" # kept\n'
        text = ps.render_file(base_text, {"project": {"notes": ""}}, {"project": {"notes": "a\nb: c\n- d"}},
                              {"phase": "voyager1"})
        self.assertEqual(yaml.safe_load(text)["project"]["notes"], "a\nb: c\n- d")


class FailedSaveLeavesNothingTests(_GitCheckoutCase):
    """A save that fails after it began leaves the checkout as it was."""

    def test_rendered_text_that_does_not_parse_is_never_written(self):
        original = ps.render_file
        ps.render_file = lambda *args, **kwargs: "project:\n  notes: 'unclosed\n"
        try:
            with self.assertRaises(ValueError) as caught:
                self.store.save_branch("voyager1", "default", "broken", "d", "w", self.notes("fine"), "LO")
        finally:
            ps.render_file = original
        self.assertIn("would not parse", str(caught.exception))
        self.assert_untouched()

    def test_rendered_text_that_reads_back_different_is_never_written(self):
        original = ps.render_file
        ps.render_file = lambda *args, **kwargs: original(*args, **kwargs).replace("fine", "other")
        try:
            with self.assertRaises(ValueError) as caught:
                self.store.save_branch("voyager1", "default", "drift", "d", "w", self.notes("fine"), "LO")
        finally:
            ps.render_file = original
        self.assertIn("project.notes", str(caught.exception))
        self.assert_untouched()

    def test_a_default_save_failing_at_the_pointer_restores_everything(self):
        original = self.store._write_atomic
        calls = []

        def second_write_fails(path, text):
            calls.append(path)
            if len(calls) == 2:
                raise OSError(f"cannot write {path}: disk full")
            original(path, text)

        self.store._write_atomic = second_write_fails
        with self.assertRaises(OSError):
            self.store.save_default("voyager1", self.notes("half way"), "d", "LO")
        self.assertEqual(len(calls), 2)
        self.assert_untouched()
        self.assertEqual((self.tmp / "voyager1" / "DEFAULT").read_text(encoding="utf-8"), "v1.0.0\n")

    def test_a_branch_save_failing_on_reload_removes_the_file_and_its_folder(self):
        original = self.store.load

        def reload_fails(phase, ref):
            if ref.startswith("branches/reload/"):
                raise ValueError("cannot read the file just written")
            return original(phase, ref)

        self.store.load = reload_fails
        with self.assertRaises(ValueError):
            self.store.save_branch("voyager1", "default", "reload", "d", "w", self.notes("fine"), "LO")
        self.assert_untouched()
        self.assertFalse((self.tmp / "voyager1" / "branches" / "reload").exists())

    def test_a_custom_overwrite_failing_restores_the_old_file(self):
        self.store.save_custom("voyager1", "run_1", self.notes("first"), "LO")
        _git_setup(self.tmp, "add", "-A")
        _git_setup(self.tmp, "commit", "-q", "-m", "custom run_1")
        pending_before = self.store.pending_paths
        before = (self.tmp / "voyager1" / "custom" / "run_1.yaml").read_bytes()
        original = self.store.load

        def reload_fails(phase, ref):
            if ref == "custom/run_1":
                raise ValueError("cannot read the file just written")
            return original(phase, ref)

        self.store.load = reload_fails
        with self.assertRaises(ValueError):
            self.store.save_custom("voyager1", "run_1", self.notes("second"), "LO", overwrite=True)
        self.assertEqual((self.tmp / "voyager1" / "custom" / "run_1.yaml").read_bytes(), before)
        self.assertEqual(status(self.tmp), "")
        self.assertEqual(self.store.pending_paths, pending_before)

    def test_no_temporary_file_is_left_when_a_write_fails(self):
        target = self.tmp / "voyager1" / "branches" / "gone" / "v1.0.0.yaml"
        original = ps.os.fsync

        def fsync_fails(_fd):
            raise OSError("fsync failed")

        ps.os.fsync = fsync_fails
        try:
            with self.assertRaises(OSError):
                self.store._write_atomic(target, "a: 1\n")
        finally:
            ps.os.fsync = original
        self.assertEqual(list(target.parent.glob(".*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
