#!/usr/bin/env python3
"""
Module: tests/test_stores_cli.py
Purpose: Tests of the terminal command that adds a place to the 3D store
         settings (voyagertools/stores_cli.py): the dry run tests and saves
         nothing, --apply needs the exact sentence, a passed write test saves
         the place at the end of its list exactly as the Stores pane does,
         and every refusal (failed test, unknown share, duplicate, hostile
         text, bad initials, bad reserve) saves nothing.
Inputs:  the stand-ins of tests/test_stores_pane.py (a made-up settings file
         in a temporary folder, a stand-in path library); no network, no
         server, no real settings file.
Outputs: unittest results.

Run from the clone root:
    /usr/bin/python3 -m unittest tests.test_stores_cli -v
"""
from __future__ import annotations

import unittest

from tests.test_stores_pane import NEW_ROOT, NEW_SHARE, StoresCase
from voyagertools import stores_cli

SENTENCE = f"Add {NEW_SHARE} to the finished list."


class AddPlaceCommand(StoresCase):
    def run_cli(self, *extra, share=NEW_SHARE, role="finished", reserve="1000", initials="lo"):
        """Run the command; returns (exit code, the lines it said)."""
        lines = []
        code = stores_cli.main(["add-place", "--share", share, "--role", role, "--reserve-gb", reserve,
                                "--initials", initials, *extra], say=lines.append)
        return code, lines

    def test_dry_run_tests_and_saves_nothing(self):
        before = self.file_bytes()
        code, lines = self.run_cli()
        self.assertEqual(code, stores_cli.EXIT_OK, lines)
        self.assertIn(NEW_ROOT, lines[0])
        self.assertIn("position 2 of the finished list", lines[0])
        self.assertIn(SENTENCE, lines[1])
        self.assertEqual((self.tested, self.layout.saves, self.file_bytes()), ([], [], before))

    def test_apply_saves_at_the_end_of_the_list_as_the_pane_does(self):
        code, lines = self.run_cli("--apply", "--confirm", SENTENCE)
        self.assertEqual(code, stores_cli.EXIT_OK, lines)
        data = self.fixture()
        self.assertEqual(data["stores"]["finished"]["places"], ["archivea_test", "archiveb_test"])
        entry = data["places"][-1]
        self.assertEqual((entry["name"], entry["share"], entry["root"], entry["reserve_gb"], entry["status"]),
                         ("archiveb_test", NEW_SHARE, NEW_ROOT, 1000, "active"))
        self.assertEqual((len(self.tested), self.layout.saves), (1, ["LO"]))
        self.assertIn("position 2 of the finished list", lines[0])

    def test_apply_without_the_exact_sentence_saves_nothing(self):
        before = self.file_bytes()
        for confirm in ("", "yes", SENTENCE.lower(), SENTENCE + " ", f"Add {NEW_SHARE} to the working list."):
            code, lines = self.run_cli("--apply", "--confirm", confirm)
            self.assertEqual(code, stores_cli.EXIT_REFUSED, (confirm, lines))
        self.assertEqual((self.tested, self.layout.saves, self.file_bytes()), ([], [], before))

    def test_a_failed_write_test_saves_nothing(self):
        before = self.file_bytes()
        self.test_result = "failed"
        code, lines = self.run_cli("--apply", "--confirm", SENTENCE)
        self.assertEqual(code, stores_cli.EXIT_REFUSED)
        self.assertIn("write test", lines[0])
        self.assertEqual((self.layout.saves, self.file_bytes()), ([], before))

    def test_an_unknown_share_and_a_duplicate_are_refused(self):
        before = self.file_bytes()
        code, lines = self.run_cli(share="Nowhere_TEST")
        self.assertEqual(code, stores_cli.EXIT_REFUSED)
        self.assertIn("No volume", lines[0])
        code, lines = self.run_cli("--apply", "--confirm", "Add ArchiveA_TEST to the finished list.",
                                   share="ArchiveA_TEST")
        self.assertEqual(code, stores_cli.EXIT_REFUSED)
        self.assertIn("already a place", lines[0])
        self.assertEqual((self.tested, self.layout.saves, self.file_bytes()), ([], [], before))

    def test_hostile_and_malformed_values_are_refused_before_the_server_is_asked(self):
        before = self.file_bytes()
        asked = []
        stores_cli.stores_pane.deps.find_share_roots = lambda share: asked.append(share) or []
        for share in ("a b", "../x", "x;rm -rf /", "$(id)", "x'y", "", "-x", "a/b", "x\ny"):
            code, _lines = self.run_cli(share=share)   # argparse itself refuses a value that opens with a dash
            self.assertIn(code, (stores_cli.EXIT_REFUSED, stores_cli.EXIT_BAD_ARGUMENTS), share)
        for initials in ("L", "LOLOL", "L0", "", "<b>"):
            self.assertEqual(self.run_cli(initials=initials)[0], stores_cli.EXIT_REFUSED, initials)
        for reserve in ("-1", "0x10", "1.5", "99999999999"):
            self.assertIn(self.run_cli(reserve=reserve)[0],
                          (stores_cli.EXIT_REFUSED, stores_cli.EXIT_BAD_ARGUMENTS), reserve)
        self.assertEqual(self.run_cli(role="raw")[0], stores_cli.EXIT_BAD_ARGUMENTS)
        self.assertEqual((asked, self.tested, self.layout.saves, self.file_bytes()), ([], [], [], before))

    def test_dry_run_refuses_what_apply_would_refuse(self):
        before = self.file_bytes()
        code, lines = self.run_cli(share="ArchiveA_TEST")
        self.assertEqual(code, stores_cli.EXIT_REFUSED, lines)
        self.assertIn("already a place", lines[0])
        self.found["Archive-11"] = ["/volume97/Archive-11"]
        code, lines = self.run_cli(share="Archive-11")
        self.assertEqual(code, stores_cli.EXIT_REFUSED, lines)
        self.assertEqual((self.tested, self.layout.saves, self.file_bytes()), ([], [], before))

    def test_an_error_that_is_not_a_refusal_ends_in_one_sentence(self):
        before = self.file_bytes()
        for error in (RuntimeError("the driver's reading cache is not there"), ImportError("no module driver.remote"),
                      OSError(28, "No space left on device")):
            def raising(place, error=error):
                raise error
            stores_cli.stores_pane.deps.candidate_write_test = raising
            code, lines = self.run_cli("--apply", "--confirm", SENTENCE)
            self.assertEqual(code, stores_cli.EXIT_REFUSED, lines)
            self.assertEqual(len(lines), 1)
            self.assertIn("nothing was saved", lines[0])
            self.assertIn(type(error).__name__, lines[0])
        self.assertEqual((self.layout.saves, self.file_bytes()), ([], before))

    def test_a_settings_file_changed_under_the_command_is_refused(self):
        def changing_test(place):
            data = self.fixture()
            data["saved_by"] = "ZZ"
            self.write_fixture(data)
            return {"place": place.name, "write_test": "passed", "error": None}
        stores_cli.stores_pane.deps.candidate_write_test = changing_test
        code, lines = self.run_cli("--apply", "--confirm", SENTENCE)
        self.assertEqual(code, stores_cli.EXIT_REFUSED, lines)
        self.assertNotIn("archiveb_test", self.fixture()["stores"]["finished"]["places"])


if __name__ == "__main__":
    unittest.main()
