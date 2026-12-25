#!/usr/bin/env python3
"""
Module: tests/test_review_recheck_pins.py
Purpose: Pins the pure parts of the review pane's recheck controls
         (static/vt_review.js, decision D8 of the 2026-11-12 manual edit
         admin recheck plan): the window names and addresses that must equal
         the manual edit module's own (so a window already open for the
         transect is reused), the rule for offering Mark done and Open the
         walkthrough (can_recheck, interface I4), the button label that
         follows recheck_open, the line for a transect that left review, and
         static source guards: the routes, the poll constants, the three
         tooltips and the prose rules on them.
Inputs:  the clone's static/vt_review.js; node.
Outputs: unittest results; nothing is written.

Run from the clone root:
    python3 -m unittest tests.test_review_recheck_pins -v
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_review_pins import BANNED_WORD, DASHES, NODE, REVIEW_JS, run_node  # noqa: E402

JOB = "ME-20261104-151742-MG"
PSX = "SVN_T2_2023_2025.psx"


@unittest.skipUnless(NODE, "node is not installed on this box")
class RecheckHelpers(unittest.TestCase):
    def test_window_names_equal_the_manual_edit_modules_names(self):
        got = run_node(f"""return [h.checksWindowName({JOB!r}, {PSX!r}), h.walkthroughWindowName({JOB!r}),
            h.checksWindowName("ME-1", "A b/c.PSX"), h.walkthroughWindowName("ME 1/x")];""")
        self.assertEqual(got, ["manual-edit-checks-ME-20261104-151742-MG-SVN_T2_2023_2025",
                               "manual-edit-walkthrough-ME-20261104-151742-MG",
                               "manual-edit-checks-ME-1-A-b-c", "manual-edit-walkthrough-ME-1-x"])

    def test_addresses_carry_the_job_and_the_transect_encoded(self):
        got = run_node(f"""return [h.walkthroughUrl({JOB!r}, {PSX!r}), h.checksUrl({JOB!r}, {PSX!r}),
            h.walkthroughUrl("a&b", "c d.psx")];""")
        self.assertEqual(got[0], f"/popout/manual-edit?job={JOB}&psx={PSX}")
        self.assertEqual(got[1], f"/popout/manual-edit-checks?job={JOB}&psx={PSX}")
        self.assertEqual(got[2], "/popout/manual-edit?job=a%26b&psx=c%20d.psx")

    def test_the_controls_are_offered_only_for_a_transect_in_review_that_can_recheck(self):
        got = run_node("""return [
          h.recheckOffered({state: "review", can_recheck: true}),
          h.recheckOffered({state: "review"}),
          h.recheckOffered({state: "review", can_recheck: false}),
          h.recheckOffered({state: "upload", can_recheck: true}),
          h.recheckOffered({state: "editing"}),
          h.recheckOffered(null), h.recheckOffered("review"), h.recheckOffered({})];""")
        self.assertEqual(got, [True, True, False, False, False, False, False, False])

    def test_the_button_reads_open_the_checks_window_while_a_recheck_is_open(self):
        got = run_node("""return [h.recheckLabel({recheck_open: true}), h.recheckLabel({recheck_open: false}),
          h.recheckLabel({}), h.recheckLabel(null), h.recheckLabel({recheck_open: "yes"})];""")
        self.assertEqual(got, ["Open the checks window", "Mark done", "Mark done", "Mark done", "Mark done"])

    def test_polling_is_wanted_only_for_an_open_recheck_in_review(self):
        got = run_node("""return [h.recheckPolling({state: "review", recheck_open: true}),
          h.recheckPolling({state: "review", recheck_open: false}), h.recheckPolling({state: "upload", recheck_open: true}),
          h.recheckPolling(null)];""")
        self.assertEqual(got, [True, False, False, False])

    def test_the_line_for_a_transect_that_left_review_names_where_it_went(self):
        got = run_node("""return [h.leftReviewLine("upload"), h.leftReviewLine("editing"), h.leftReviewLine("odd"),
          h.leftReviewLine(undefined)];""")
        self.assertEqual(got[0], "The check again is finished: the transect is now marked for upload.")
        self.assertEqual(got[1], "The check again is finished: the transect is now on the edit bench.")
        self.assertEqual(got[2], "The check again is finished: the transect is now odd.")
        self.assertEqual(got[3], "The check again is finished: the transect is now not recorded.")

    def test_the_rule_words_cover_the_six_checks(self):
        got = run_node("""return [h.RULE_WORDS, h.LEVEL_ROLES];""")
        self.assertEqual(sorted(got[0]), ["align", "chunks", "faces", "scale", "steps", "transform"])
        self.assertEqual(got[1], {"ok": "check-passed", "warn": "role-attention", "stop": "role-failed"})


class RecheckSource(unittest.TestCase):
    def source(self) -> str:
        return REVIEW_JS.read_text(encoding="utf-8")

    def test_routes_sizes_and_poll_constants(self):
        js = self.source()
        self.assertIn('"/done"', js)
        self.assertIn('var WORKSPACE_POPOUT_URL = "/popout/manual-edit";', js)
        self.assertIn('var CHECKS_POPOUT_URL = "/popout/manual-edit-checks";', js)
        self.assertIn('var WALKTHROUGH_WINDOW_PREFIX = "manual-edit-walkthrough-";', js)
        self.assertIn('var CHECKS_WINDOW_PREFIX = "manual-edit-checks-";', js)
        self.assertIn("var POPOUT_WIDTH = 440;", js)
        self.assertIn("var CHECKS_WIDTH = 560;", js)
        self.assertIn("var RECHECK_POLL_MS = 5000;", js)
        self.assertIn("var RECHECK_POLL_LIMIT_MS = 30 * 60 * 1000;", js)
        self.assertNotIn("start=1", js, "the pane posts /done itself; the checks window must not post it again")

    def test_new_tips_follow_the_tooltip_rule(self):
        got = run_node("""return [h.TIPS.markDone, h.TIPS.checksWindow, h.TIPS.walkthrough];""")
        self.assertEqual(len(got), 3)
        for tip in got:
            with self.subTest(tip=tip[:30]):
                self.assertRegex(tip, r"^[A-Z][a-z]+ ")
                self.assertFalse(tip.startswith("You"))
                self.assertTrue(tip.endswith("."))
                self.assertLessEqual(tip.count(". ") + 1, 2)
                self.assertIn("VICARIUS", tip.split(". ", 1)[-1])
                for banned in ("above", "below", "this tab", "this window", "this pane", "this screen"):
                    self.assertNotIn(banned, tip.lower())

    def test_new_lines_follow_the_prose_rules(self):
        js = self.source()
        self.assertFalse(BANNED_WORD.search(js))
        self.assertFalse(any(d in js for d in DASHES))
        self.assertNotIn("UVI", js)
        self.assertIsNone(re.search(r"[\U0001F300-\U0001FAFF☀-➿]", js))

    def test_no_dead_timer_left_running_after_unmount(self):
        js = self.source()
        unmount = js[js.index("unmount: function ()"):]
        self.assertIn("stopPolling()", unmount[:400])


class AssetVersion(unittest.TestCase):
    def test_the_asset_version_moved_past_the_one_shipped_before_the_review_pane_changed(self):
        text = (Path(__file__).resolve().parent.parent / "voyagertools" / "views.py").read_text()
        self.assertNotIn('ASSET_VERSION = "20261105a"', text)
        version = re.search(r'^ASSET_VERSION = "([0-9]{8}[a-z])"', text, re.MULTILINE)
        self.assertIsNotNone(version)
        self.assertGreaterEqual(version.group(1), "20261114a")


if __name__ == "__main__":
    unittest.main()

