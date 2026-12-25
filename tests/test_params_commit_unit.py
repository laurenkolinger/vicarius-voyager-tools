"""
Module: tests/test_params_commit_unit.py
Purpose: Proves that a parameter save from the panel is one unit, from its
         first write to its git commit, under one lock. When git add or git
         commit fails, every file and folder the save wrote is put back, the
         checkout's `git status --porcelain` is clean, HEAD has not moved, the
         default served afterwards is the old default, and the person reads
         one sentence naming the setting and saying nothing was saved. A
         failed history line undoes only what its own save wrote. A failed
         push after a good commit keeps the commit. When the put-back itself
         fails, the person is told which paths are left changed and the next
         save refuses until they are settled.
Inputs:  a throwaway git repository under the test's temporary folder, seeded
         with the store's two-phase test layout; never the real parameter
         checkout.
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

from flask import Flask

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from voyagertools import paramsstore as ps  # noqa: E402
from voyagertools import views  # noqa: E402
from test_paramsstore import seed_checkout  # noqa: E402

FIXED_NOW = "2026-12-25T13:30:00-04:00"
TEST_IDENTITY = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
HISTORY_FAILURE = "The settings history cannot be written (disk full); nothing was saved."


def git(root: Path, *args: str) -> str:
    """Run git in the throwaway repository with a made-up identity; return stdout."""
    done = subprocess.run(["git", *TEST_IDENTITY, *args], cwd=str(root), check=True,
                          capture_output=True, text=True)
    return done.stdout


class FailingGit:
    """Real git with the made-up identity, except that the named subcommands
    answer exit 1 the way a locked index or a full disk would."""

    def __init__(self, *failing: str):
        self.failing = set(failing)
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], cwd: Path) -> ps.GitResult:
        self.calls.append(list(args))
        if args[0] in self.failing:
            return ps.GitResult(1, "", f"injected {args[0]} failure")
        return ps.run_git_subprocess([*TEST_IDENTITY, *args], cwd)


class CommitUnitCase(unittest.TestCase):
    """The params routes over a throwaway git repository; each request gets a
    fresh store, as the panel does, so nothing carries over in memory."""

    def setUp(self):
        if not shutil.which("git"):
            self.skipTest("git is not installed on this box")
        self.tmp = Path(tempfile.mkdtemp(prefix="vt-commit-unit-"))
        seed_checkout(self.tmp)
        (self.tmp / ".gitignore").write_text(".store.lock\n", encoding="utf-8")
        git(self.tmp, "init", "-q")
        git(self.tmp, "add", "-A")
        git(self.tmp, "commit", "-q", "-m", "seed")
        self.seed_head = self.head()
        self.runner = FailingGit()
        self.recorded = []
        self._saved = {k: getattr(views.deps, k) for k in vars(views.deps)}
        views.deps.is_locked = lambda: False
        views.deps.is_admin = lambda: True
        views.deps.params_store = lambda: ps.ParamsStore(self.tmp, run_git=self.runner, now=lambda: FIXED_NOW)
        views.deps.record_setting = lambda *args: self.recorded.append(args) or FIXED_NOW
        app = Flask(__name__)
        app.secret_key = "test"
        app.register_blueprint(views.voyager_tools_bp)
        self.client = app.test_client()

    def tearDown(self):
        for key, value in self._saved.items():
            setattr(views.deps, key, value)
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.assertFalse(self.tmp.exists())

    # -- helpers --

    def head(self) -> str:
        return git(self.tmp, "rev-parse", "HEAD").strip()

    def status(self) -> str:
        return git(self.tmp, "status", "--porcelain", "--untracked-files=all")

    def default_file(self) -> str:
        return (self.tmp / "voyager1" / "DEFAULT").read_text(encoding="utf-8").strip()

    def values(self, frames: int = 900) -> dict:
        values = ps.ParamsStore(self.tmp).load("voyager1", "default").values
        values["processing"]["frames_per_transect"] = frames
        return values

    def save_default(self, frames: int = 900):
        return self.client.post("/voyager-tools/api/params/default", json={
            "phase": "voyager1", "values": self.values(frames), "description": "fewer frames",
            "initials": "LO", "confirm": True})

    def assert_nothing_saved(self, response):
        """The save was refused, the checkout and HEAD are as seeded, and the default is the old one."""
        self.assertEqual(response.status_code, 500, response.get_json())
        self.assertEqual(self.status(), "")
        self.assertEqual(self.head(), self.seed_head)
        self.assertEqual(self.default_file(), "v1.0.0")
        self.assertFalse((self.tmp / "voyager1" / "versions" / "v1.1.0.yaml").exists())


class FailedCommitTests(CommitUnitCase):
    """A git add or commit that fails puts the whole save back."""

    def test_commit_failure_puts_every_file_back_and_leaves_the_checkout_clean(self):
        self.runner.failing = {"commit"}
        response = self.save_default()
        self.assert_nothing_saved(response)
        error = response.get_json()["error"]
        self.assertTrue(error.startswith("Nothing was saved to voyager1/DEFAULT: "), error)
        self.assertIn("injected commit failure", error)
        self.assertIn(["reset", "-q", "--", "voyager1/versions/v1.1.0.yaml", "voyager1/DEFAULT"], self.runner.calls)

    def test_add_failure_puts_every_file_back(self):
        self.runner.failing = {"add"}
        response = self.save_default()
        self.assert_nothing_saved(response)
        self.assertIn("injected add failure", response.get_json()["error"])

    def test_default_served_after_a_failed_commit_is_the_old_default(self):
        self.runner.failing = {"commit"}
        self.assertEqual(self.save_default().status_code, 500)
        self.runner.failing = set()
        listing = self.client.get("/voyager-tools/api/params?phase=voyager1").get_json()
        self.assertEqual(listing["default"]["version"], "v1.0.0")
        self.assertNotIn("v1.1.0", [entry["version"] for entry in listing["entries"]])


class HistoryUndoTests(CommitUnitCase):
    """The undo of a failed history line touches only its own save's paths."""

    def test_undo_never_touches_another_saves_change(self):
        other = ps.ParamsStore(self.tmp, run_git=FailingGit(), now=lambda: FIXED_NOW, lock_wait_s=0.2)
        outcome = {}

        def second_save_then_fail(*args):
            # While the first save waits on its history line, a second save
            # tries to move the default too, then the first history line fails.
            try:
                outcome["saved"] = other.save_default("voyager1", self.values(800), "second", "LO").version
            except ps.StoreLocked:
                outcome["saved"] = None
            raise RuntimeError(HISTORY_FAILURE)

        views.deps.record_setting = second_save_then_fail
        response = self.save_default()
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.get_json()["error"], HISTORY_FAILURE)
        if outcome["saved"] is None:
            self.assertEqual(self.status(), "")
            self.assertEqual(self.default_file(), "v1.0.0")
        else:
            self.assertEqual(self.default_file(), outcome["saved"], "the first save's undo moved the second save's default back")

    def test_a_history_failure_after_a_committed_save_keeps_that_save(self):
        self.assertEqual(self.save_default(900).status_code, 200)
        first_head = self.head()

        def broken(*args):
            raise RuntimeError(HISTORY_FAILURE)

        views.deps.record_setting = broken
        self.assertEqual(self.save_default(800).status_code, 500)
        self.assertEqual(self.status(), "")
        self.assertEqual(self.head(), first_head)
        self.assertEqual(self.default_file(), "v1.1.0")
        self.assertFalse((self.tmp / "voyager1" / "versions" / "v1.2.0.yaml").exists())


class PushFailureTests(CommitUnitCase):
    """A push that fails after a good commit keeps the commit."""

    def test_push_failure_after_a_good_commit_keeps_the_commit(self):
        git(self.tmp, "remote", "add", "origin", str(self.tmp / "no-such-remote"))
        response = self.save_default()
        self.assertEqual(response.status_code, 200, response.get_json())
        result = response.get_json()["git"]
        self.assertTrue(result["committed"])
        self.assertFalse(result["pushed"])
        self.assertIn("kept here and not yet on GitHub", result["detail"])
        self.assertIn("the next save pushes it", result["detail"])
        self.assertNotEqual(self.head(), self.seed_head)
        self.assertEqual(self.status(), "")
        self.assertEqual(self.default_file(), "v1.1.0")


class FailedPutBackTests(CommitUnitCase):
    """A put-back that fails is named, and the next save refuses until it is settled."""

    def test_a_failed_put_back_names_the_paths_left_and_the_next_save_refuses(self):
        self.runner.failing = {"commit", "reset"}
        response = self.save_default()
        self.assertEqual(response.status_code, 500)
        error = response.get_json()["error"]
        self.assertIn("voyager1/DEFAULT", error)
        self.assertIn("voyager1/versions/v1.1.0.yaml", error)
        self.assertIn("the next save refuses until", error)
        self.assertEqual(self.head(), self.seed_head)
        left = self.status()
        self.assertNotEqual(left, "", "the index still holds the save, as the message says")

        self.runner.failing = set()
        refused = self.save_default(800)
        self.assertEqual(refused.status_code, 500)
        self.assertIn("voyager1/DEFAULT", refused.get_json()["error"])
        self.assertIn("committed or put back", refused.get_json()["error"])
        self.assertEqual(self.status(), left, "the refused save wrote nothing")
        self.assertFalse((self.tmp / "voyager1" / "versions" / "v1.2.0.yaml").exists())


if __name__ == "__main__":
    unittest.main()
