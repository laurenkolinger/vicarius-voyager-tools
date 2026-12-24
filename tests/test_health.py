"""
Module: tests/test_health.py
Purpose: The health route answers the contract shape with no admin session,
         while the module is locked, and says plainly when module.yaml cannot
         be read; the commit is read from .git without running git; a
         module.yaml, HEAD, branch file or packed-refs that is not UTF-8 text
         gives "unknown" or null, never a server error.
Inputs:  temporary folders only.
Outputs: unittest results.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import yaml
from flask import Flask

CLONE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CLONE))

from voyagertools import health, views  # noqa: E402

HEALTH_PATH = "/voyager-tools/api/health"
KEYS = {"status", "module", "version", "commit", "contract", "locked"}
FULL = "0123456789abcdef0123456789abcdef01234567"
# Bytes no UTF-8 decoder accepts: a lone continuation byte, an overlong
# start byte and a truncated multi-byte sequence.
NOT_UTF8 = b"\x80\xc0\xff\xfe name: \xe2\x28\xa1\n"


class HealthRoute(unittest.TestCase):
    """The route as the desktop serves it, on a bare Flask app."""

    def setUp(self):
        self._locked = views.deps.is_locked
        self.locked = False
        views.deps.is_locked = lambda: self.locked
        app = Flask(__name__)
        app.secret_key = "test"
        app.register_blueprint(views.voyager_tools_bp)
        self.client = app.test_client()

    def tearDown(self):
        views.deps.is_locked = self._locked

    def test_health_matches_the_contract(self):
        r = self.client.get(HEALTH_PATH)
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertEqual(set(body), KEYS)
        declared = yaml.safe_load((CLONE / "module.yaml").read_text(encoding="utf-8"))
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["module"], "voyager_tools")
        self.assertEqual(body["version"], declared["version"])
        self.assertEqual(body["contract"], declared.get("contract", 1))
        self.assertIs(body["locked"], False)

    def test_health_needs_no_admin_session(self):
        self.assertNotEqual(self.client.get(HEALTH_PATH).status_code, 401)

    def test_health_answers_while_locked(self):
        self.locked = True
        r = self.client.get(HEALTH_PATH)
        self.assertEqual(r.status_code, 200)
        self.assertIs(r.get_json()["locked"], True)
        self.assertEqual(self.client.get("/voyager-tools/api/state").status_code, 423)

    def test_health_without_module_yaml_answers_500_with_a_message(self):
        original = health.MODULE_DIR
        with tempfile.TemporaryDirectory() as tmp:
            real = health.build_health

            def broken(locked, module_dir=Path(tmp)):
                return real(locked, module_dir)
            health.build_health = broken
            try:
                r = self.client.get(HEALTH_PATH)
            finally:
                health.build_health = real
        self.assertEqual(r.status_code, 500)
        self.assertIn("module.yaml", r.get_json()["error"])
        self.assertEqual(health.MODULE_DIR, original)


class NotUtf8Route(unittest.TestCase):
    """The route answers 200 when module.yaml or .git/HEAD holds bytes that are not UTF-8 text."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vt_health_bytes_"))
        self._locked = views.deps.is_locked
        views.deps.is_locked = lambda: False
        self._build = health.build_health
        health.build_health = lambda locked, module_dir=self.tmp: self._build(locked, module_dir)
        app = Flask(__name__)
        app.secret_key = "test"
        app.register_blueprint(views.voyager_tools_bp)
        self.client = app.test_client()

    def tearDown(self):
        health.build_health = self._build
        views.deps.is_locked = self._locked
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_module_yaml_that_is_not_utf8_answers_unknown_not_500(self):
        (self.tmp / "module.yaml").write_bytes(NOT_UTF8)
        r = self.client.get(HEALTH_PATH)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"status": "ok", "module": "unknown", "version": "unknown",
                                        "commit": None, "contract": None, "locked": False})

    def test_git_head_that_is_not_utf8_answers_a_null_commit_not_500(self):
        (self.tmp / "module.yaml").write_text('name: "voyager_tools"\nversion: "9.9.9"\ncontract: 2\n', encoding="utf-8")
        (self.tmp / ".git").mkdir()
        (self.tmp / ".git" / "HEAD").write_bytes(NOT_UTF8)
        r = self.client.get(HEALTH_PATH)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"status": "ok", "module": "voyager_tools", "version": "9.9.9",
                                        "commit": None, "contract": 2, "locked": False})

    def test_both_files_not_utf8_still_answer_every_key(self):
        (self.tmp / "module.yaml").write_bytes(NOT_UTF8)
        (self.tmp / ".git").mkdir()
        (self.tmp / ".git" / "HEAD").write_bytes(NOT_UTF8)
        r = self.client.get(HEALTH_PATH)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(set(r.get_json()), KEYS)
        self.assertEqual(r.get_json()["version"], "unknown")
        self.assertIsNone(r.get_json()["commit"])


class CommitReader(unittest.TestCase):
    """read_commit never runs git."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vt_health_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_detached_head_gives_seven_characters(self):
        (self.tmp / ".git").mkdir()
        (self.tmp / ".git" / "HEAD").write_text(FULL + "\n", encoding="utf-8")
        self.assertEqual(health.read_commit(self.tmp), FULL[:7])

    def test_branch_head_follows_the_loose_ref_then_packed_refs(self):
        git = self.tmp / ".git"
        (git / "refs" / "heads").mkdir(parents=True)
        (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (git / "refs" / "heads" / "main").write_text(FULL + "\n", encoding="utf-8")
        self.assertEqual(health.read_commit(self.tmp), FULL[:7])
        (git / "refs" / "heads" / "main").unlink()
        (git / "packed-refs").write_text(f"# pack-refs\n{FULL} refs/heads/main\n", encoding="utf-8")
        self.assertEqual(health.read_commit(self.tmp), FULL[:7])

    def test_git_as_a_file_or_garbage_gives_none(self):
        (self.tmp / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")
        self.assertIsNone(health.read_commit(self.tmp))
        os.remove(self.tmp / ".git")
        (self.tmp / ".git").mkdir()
        (self.tmp / ".git" / "HEAD").write_text("not a commit\n", encoding="utf-8")
        self.assertIsNone(health.read_commit(self.tmp))

    def test_a_ref_that_climbs_out_of_git_is_not_followed(self):
        (self.tmp / ".git").mkdir()
        (self.tmp / "outside").write_text(FULL, encoding="utf-8")
        (self.tmp / ".git" / "HEAD").write_text("ref: ../outside\n", encoding="utf-8")
        self.assertIsNone(health.read_commit(self.tmp))

    def test_a_head_branch_file_or_packed_refs_that_is_not_utf8_gives_none(self):
        git = self.tmp / ".git"
        (git / "refs" / "heads").mkdir(parents=True)
        (git / "HEAD").write_bytes(NOT_UTF8)
        self.assertIsNone(health.read_commit(self.tmp))
        (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (git / "refs" / "heads" / "main").write_bytes(NOT_UTF8)
        self.assertIsNone(health.read_commit(self.tmp))
        (git / "refs" / "heads" / "main").unlink()
        (git / "packed-refs").write_bytes(NOT_UTF8 + f"{FULL} refs/heads/main\n".encode())
        self.assertIsNone(health.read_commit(self.tmp))

    def test_module_yaml_that_is_not_utf8_reads_as_unknown(self):
        (self.tmp / "module.yaml").write_bytes(NOT_UTF8)
        self.assertIsNone(health.read_contract(self.tmp))
        self.assertEqual(health.build_health(True, self.tmp),
                         {"status": "ok", "module": health.UNKNOWN, "version": health.UNKNOWN,
                          "commit": None, "contract": None, "locked": True})

    def test_unreadable_yaml_raises_health_error(self):
        (self.tmp / "module.yaml").write_text(": : [", encoding="utf-8")
        with self.assertRaises(health.HealthError):
            health.build_health(False, self.tmp)
        (self.tmp / "module.yaml").write_text("name: x\n", encoding="utf-8")
        with self.assertRaises(health.HealthError):
            health.build_health(False, self.tmp)


class StandaloneAlias(unittest.TestCase):
    """The test host also answers at /api/health."""

    def test_alias_serves_the_same_body(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("vt_standalone_for_health", CLONE / "standalone_app.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        client = mod.create_app(admin_pin="x").test_client()
        a = client.get("/api/health")
        b = client.get(HEALTH_PATH)
        self.assertEqual(a.status_code, 200)
        self.assertEqual(a.get_json(), b.get_json())


if __name__ == "__main__":
    unittest.main()
