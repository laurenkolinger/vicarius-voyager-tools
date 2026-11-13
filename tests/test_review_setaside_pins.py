#!/usr/bin/env python3
"""
Module: tests/test_review_setaside_pins.py
Purpose: Pins the pure parts of the set-aside block of the review pane
         (static/vt_setaside.js) under node: the row states built from the
         manual edit module's set-aside read and the dossier's left_out, the
         reasons line, the tooltips and sentences, escaping, and the source
         guards for the prose rules and the small hooks in vt_review.js,
         vt_timelines.js and views.py.
Inputs:  the clone's static scripts and voyagertools/views.py; node.
Outputs: unittest results; nothing is written.

Run from the clone root:
    python3 -m unittest tests.test_review_setaside_pins -v
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_review_pins import BANNED_WORD, DASHES  # noqa: E402

CLONE = HERE.parent
SETASIDE_JS = CLONE / "static" / "vt_setaside.js"
NODE = shutil.which("node")
EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿]")


def run_node(body: str) -> object:
    """Run a snippet under node with vt_setaside.js loaded as `h`; return the JSON it prints."""
    script = ("const h = require(" + json.dumps(str(SETASIDE_JS)) + ");\n"
              "const out = (function () {\n" + body + "\n})();\n"
              "process.stdout.write(JSON.stringify(out));\n")
    done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30)
    if done.returncode != 0:
        raise AssertionError("node failed: " + done.stderr[-1500:])
    return json.loads(done.stdout)


CHUNKS = """[
  {label: "A_2023", state: "", note: "", by: "", at: "", flag: null},
  {label: "B_2024", state: "", note: "", by: "", at: "", flag: {reason: "Reef <b>covered</b> in silt", by: "MG", at: "2026-11-12T10:05:00-04:00"}},
  {label: "C_2025", state: "set_aside", note: "Not a true replicate", by: "LO", at: "2026-11-12T11:00:00-04:00", flag: null},
  {label: "D_2026", state: "lifted", note: "Fixed it", by: "LO", at: "2026-11-12T12:00:00-04:00", flag: null}
]"""


@unittest.skipUnless(NODE, "node is not installed on this box")
class Helpers(unittest.TestCase):
    def test_node_check(self):
        done = subprocess.run([NODE, "--check", str(SETASIDE_JS)], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_one_row_per_timepoint_with_its_state(self):
        html = run_node(f"return h.blockHtml({{recheck_open: false}}, {CHUNKS}, {{canSetAside: true}});")
        for label in ("A_2023", "B_2024", "C_2025", "D_2026"):
            self.assertIn(label, html)
        self.assertEqual(html.count('class="vt-setaside-row"'), 4)
        for word in ("ordinary", "flagged", "set aside", "mark lifted"):
            self.assertIn(">" + word + "<", html)
        self.assertIn("Flagged by MG", html)
        self.assertEqual(html.count("covered"), 1, "the editor's reason is shown once, in the note box")
        self.assertIn("Set aside by LO: Not a true replicate", html)
        self.assertIn("Mark lifted by LO: Fixed it", html)
        self.assertIn("2026-11-12 10:05 AST", html)
        self.assertNotIn("<b>covered", html)

    def test_the_note_of_a_flagged_timepoint_starts_as_the_editors_reason(self):
        html = run_node(f"return h.blockHtml({{}}, {CHUNKS}, {{canSetAside: true}});")
        flagged = [part for part in html.split('class="vt-setaside-row"') if 'data-chunk="B_2024"' in part][0]
        self.assertRegex(flagged, r'<textarea[^>]*data-action="note"[^>]*>Reef &lt;b&gt;covered&lt;/b&gt; in silt</textarea>')
        for button in ("set-aside", "flag-clear"):
            self.assertIn('data-action="' + button + '"', flagged)
        self.assertNotIn('data-action="lift"', flagged)

    def test_controls_per_state(self):
        out = run_node(f"""var rows = {CHUNKS}.map(function (c) {{
          var html = h.blockHtml({{}}, [c], {{canSetAside: true}});
          return ["set-aside-open", "set-aside", "flag-clear", "lift", "note"].filter(function (a) {{ return html.indexOf('data-action="' + a + '"') !== -1; }});
        }}); return rows;""")
        self.assertEqual(out, [["set-aside-open"], ["set-aside", "flag-clear", "note"], ["lift", "note"], []])

    def test_buttons_are_off_for_an_empty_note_and_while_a_check_again_is_open(self):
        out = run_node(f"""var open = h.blockHtml({{recheck_open: true}}, {CHUNKS}, {{canSetAside: true}});
          var plain = h.blockHtml({{}}, [{{label: "A", state: "", flag: null}}], {{canSetAside: true}});
          var refused = h.blockHtml({{}}, [{{label: "A", state: "", flag: null}}], {{canSetAside: false, refusal: "Not in admin review."}});
          return [(open.match(/<button[^>]*data-action="[a-z-]+"[^>]* disabled/g) || []).length, plain.indexOf("disabled") !== -1,
                  open.indexOf("Waits for the check again, which is running now.") !== -1, refused.indexOf("Not in admin review.") !== -1,
                  / disabled/.test(refused)];""")
        self.assertEqual(out, [4, False, True, True, True])

    def test_an_unflagged_timepoint_shows_only_a_set_aside_link_until_it_is_opened(self):
        out = run_node("""var closed = h.blockHtml({}, [{label: "A", state: "", flag: null}], {canSetAside: true});
          var buttons = (closed.match(/<button[^>]*data-action="[a-z-]+"/g) || []).map(function (b) { return b.match(/data-action="([a-z-]+)"/)[1]; });
          return [buttons, closed.indexOf("<textarea") !== -1, closed.indexOf(h.TIPS.asideOpen) !== -1];""")
        self.assertEqual(out, [["set-aside-open"], False, True])

    def test_a_flagged_timepoint_names_the_reason_once(self):
        html = run_node("""return h.blockHtml({}, [{label: "B", state: "", flag: {reason: "Silt everywhere", by: "MG", at: ""}}], {canSetAside: true});""")
        self.assertEqual(html.count("Silt everywhere"), 1)
        self.assertIn("Flagged by MG", html)
        self.assertNotIn("Flagged by MG:", html)

    def test_a_read_only_row_without_a_note_box_still_names_the_reason(self):
        html = run_node("""return h.blockHtml({left_out: [{label: "A", kind: "flagged", text: "Silt everywhere", by: "MG", at: ""}]}, null, {});""")
        self.assertIn("Flagged by MG: Silt everywhere", html)

    def test_a_standing_flag_gets_the_review_line(self):
        out = run_node(f"""return [h.blockHtml({{}}, {CHUNKS}, {{}}).indexOf("Mark done keeps this transect in admin review while a timepoint is flagged.") !== -1,
          h.blockHtml({{}}, [{{label: "A", state: "", flag: null}}], {{}}).indexOf("keeps this transect") !== -1];""")
        self.assertEqual(out, [True, False])

    def test_left_out_of_the_dossier_fills_what_the_read_lacks(self):
        out = run_node("""var d = {left_out: [{label: "A", kind: "flagged", text: "dirty", by: "MG", at: "2026-11-12T10:00:00-04:00"},
                                          {label: "B", kind: "set_aside", text: "gone", by: "LO", at: ""}]};
          var rows = h.rowsOf(d, [{label: "A", state: "", flag: null}, {label: "B", state: "", flag: null}]);
          return rows.map(function (r) { return [r.kind, r.reason || r.note]; });""")
        self.assertEqual(out, [["flagged", "dirty"], ["setAside", "gone"]])

    def test_without_a_read_the_dossier_alone_draws_read_only_rows_or_nothing(self):
        out = run_node("""return [h.blockHtml({left_out: [{label: "A", kind: "flagged", text: "dirty", by: "MG", at: ""}]}, null, {}),
                                  h.blockHtml({left_out: []}, null, {}), h.blockHtml({}, null, {})];""")
        self.assertIn("Flagged by MG: dirty", out[0])
        self.assertNotIn("<button type=\"button\" class=\"btn", out[0])
        self.assertEqual(out[1:], ["", ""])

    def test_the_reasons_line(self):
        out = run_node("""return [h.reasonsLine({reasons: ["failed", "flagged"]}), h.reasonsLine({reasons: ["flagged"]}),
          h.reasonsLine({reasons: ["failed", "returned"]}), h.reasonsLine({reasons: ["passed"]}), h.reasonsLine({}),
          h.reasonsLine(null), h.reasonsLine({reasons: "failed"}), h.reasonsLine({reasons: ["odd", "failed"]})];""")
        self.assertEqual(out[0], "Admin review: a check failed; a timepoint is flagged.")
        self.assertEqual(out[1], "Admin review: a timepoint is flagged.")
        self.assertEqual(out[2], "Admin review: a check failed; an admin sent it back.")
        self.assertEqual(out[3:7], ["", "", "", ""])
        self.assertEqual(out[7], "Admin review: a check failed.")

    def test_hostile_text_is_escaped_everywhere(self):
        html = run_node("""return h.blockHtml({}, [{label: '"><img src=x onerror=1>', state: "set_aside", note: "<script>1</script>",
          by: "<i>", at: "", flag: null}], {});""")
        self.assertNotIn("<img", html)
        self.assertNotIn("<script", html)
        self.assertNotIn("<i>", html.replace('<i class', ''))

    def test_the_tooltips_that_name_the_lists_use_one_wording(self):
        tips = run_node("return h.TIPS;")
        self.assertEqual(tips["head"], "An admin sets a timepoint aside when it cannot be edited to pass. VICARIUS leaves it out of the checks, "
                                       "Rescale, Align chunks, Voyager 2, VIGIL and VANGUARD, and the atlas shows it in red.")
        self.assertEqual(tips["flaggedNote"], "Edit the note; it starts as the editor's reason, up to 2,000 characters. "
                                              "VICARIUS shows the note in the checks window and in the atlas.")
        self.assertEqual(tips["clearFlag"], "Press to clear the flag. VICARIUS puts this timepoint back in the checks.")
        self.assertEqual(tips["liftedChip"], "An admin lifted the set-aside mark. VICARIUS keeps this timepoint out of Voyager 2 and VIGIL "
                                             "until Mark done has checked it.")
        self.assertTrue(tips["lift"].endswith("until Mark done has checked it."))
        for key, tip in tips.items():
            self.assertNotRegex(tip, r"\b(a|the) Mark done\b", key)
            self.assertNotIn("Align timepoints", tip, key)

    def test_the_failed_line_says_what_to_do_and_no_status_name(self):
        lines = run_node("return h.LINES;")
        self.assertEqual(lines["failed"], "The server did not answer ({status}); try again.")

    def test_the_set_aside_chip_has_its_own_hatched_variant_and_failed_stays_solid(self):
        css = (CLONE / "static" / "voyager_tools.css").read_text()
        rule = re.search(r"\.voyager-tools \.vt-setaside-state\.is-setAside \.chip \{([^}]*)\}", css)
        self.assertIsNotNone(rule, "no rule for the set-aside chip")
        self.assertIn("repeating-linear-gradient(135deg", rule.group(1))
        self.assertIn("var(--error", rule.group(1))
        roles = (CLONE / "static" / "vicarius_roles.css").read_text()
        self.assertNotIn("repeating-linear-gradient", roles, "the shared failed role stays solid")

    def test_every_tooltip_follows_the_rule(self):
        tips = run_node("return h.TIPS;")
        for key, tip in tips.items():
            self.assertFalse(tip.startswith("You"), key)
            self.assertTrue(tip.endswith("."), key)
            self.assertLessEqual(len(re.findall(r"[.!?](?: |$)", tip)), 2, key)
            self.assertNotRegex(tip, r"\b(above|below|this tab|this screen)\b", key)
        for key in ("setAside", "clearFlag", "lift"):
            self.assertRegex(tips[key], r"^Press to ")

    def test_every_control_of_a_full_block_carries_a_title(self):
        html = run_node(f"return h.blockHtml({{}}, {CHUNKS}, {{canSetAside: true}});")
        for tag in re.findall(r"<(?:button|textarea)[^>]*>", html):
            self.assertIn("title=", tag, tag)


def run_review_node(body: str) -> object:
    """Run a snippet under node with vt_review.js loaded as `h`; return the JSON it prints."""
    review_js = CLONE / "static" / "vt_review.js"
    script = ("const h = require(" + json.dumps(str(review_js)) + ");\n"
              "const out = (function () {\n" + body + "\n})();\n"
              "process.stdout.write(JSON.stringify(out));\n")
    done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30)
    if done.returncode != 0:
        raise AssertionError("node failed: " + done.stderr[-1500:])
    return json.loads(done.stdout)


@unittest.skipUnless(NODE, "node is not installed on this box")
class UploadHeldByAFlag(unittest.TestCase):
    """Mark for upload is drawn off while a flag stands, with the server's sentence as the reason."""

    def test_the_sentence_is_the_servers_for_one_and_for_two_flags(self):
        out = run_review_node("""return [
          h.uploadHeldLine({psx: "/x/MRS_T2_2023_2024.psx", left_out: [{label: "A", kind: "flagged"}, {label: "B", kind: "set_aside"}]}),
          h.uploadHeldLine({psx: "MRS_T2_2023_2024.psx", left_out: [{label: "A", kind: "flagged"}, {label: "C", kind: "flagged"}]})];""")
        self.assertEqual(out[0], "A is flagged, so MRS_T2_2023_2024.psx cannot be marked for upload; press Set aside, "
                                 "press Rebuild a timepoint, or press Clear the flag first.")
        self.assertEqual(out[1], "A, C are flagged, so MRS_T2_2023_2024.psx cannot be marked for upload; press Set aside, "
                                 "press Rebuild a timepoint, or press Clear the flag first.")

    def test_no_flag_no_sentence_whatever_the_shape(self):
        out = run_review_node("""return [h.uploadHeldLine({left_out: [{label: "B", kind: "set_aside"}]}), h.uploadHeldLine({}),
          h.uploadHeldLine(null), h.uploadHeldLine({left_out: "x"}), h.uploadHeldLine({left_out: [null, 3, {kind: "flagged"}]})];""")
        self.assertEqual(out, ["", "", "", "", ""])

    def test_a_held_upload_is_never_ready_to_record(self):
        out = run_review_node("""var held = "A is flagged, so P.psx cannot be marked for upload.";
          return [h.readyToRecord({decision: "upload", report: "ok", instructions: "", initials: "LO", uploadHeld: held}),
                  h.readyToRecord({decision: "return", report: "ok", instructions: "again", initials: "LO", uploadHeld: held}).ok];""")
        self.assertEqual(out[0], {"ok": False, "line": "A is flagged, so P.psx cannot be marked for upload."})
        self.assertIs(out[1], True)

    def test_the_new_line_follows_the_prose_rules(self):
        line = run_review_node("return h.LINES.heldByFlag;")
        self.assertNotRegex(line, r"[\u2013\u2014]")
        self.assertIsNone(BANNED_WORD.search(line))
        self.assertNotIn("chunk", line)


class Source(unittest.TestCase):
    def test_prose_rules_hold_in_the_new_file(self):
        text = SETASIDE_JS.read_text(encoding="utf-8")
        for dash in DASHES:
            self.assertNotIn(dash, text)
        self.assertIsNone(BANNED_WORD.search(text))
        self.assertIsNone(EMOJI.search(text))
        self.assertNotIn("UVI", text)

    def test_the_hooks_in_the_other_files(self):
        review = (CLONE / "static" / "vt_review.js").read_text(encoding="utf-8")
        timelines = (CLONE / "static" / "vt_timelines.js").read_text(encoding="utf-8")
        views = (CLONE / "voyagertools" / "views.py").read_text(encoding="utf-8")
        self.assertIn("VoyagerToolsSetAside", review)
        self.assertIn('data-review-part="setaside"', review)
        for source in (review, timelines):
            self.assertIn('set_aside: "Set aside"', source)
            self.assertIn('set_aside_lifted: "Mark lifted"', source)
        self.assertRegex(views, r'STATIC_SETASIDE_JS = "vt_setaside\.js"')
        self.assertRegex(views, r"STATIC_SETASIDE_JS, STATIC_REVIEW_JS")
        self.assertRegex(views, r"REVIEW_SCRIPTS = \(STATIC_JS, STATIC_UPLOADS_JS, STATIC_SETASIDE_JS, STATIC_REVIEW_JS\)")

    def test_the_css_is_scoped_to_the_module(self):
        css = (CLONE / "static" / "voyager_tools.css").read_text(encoding="utf-8")
        rules = css.split("/* set aside block */")[1]
        for selector in re.findall(r"^([^{}\n]+)\{", rules, re.M):
            self.assertTrue(selector.strip().startswith((".voyager-tools", "@media")), selector)


@unittest.skipUnless(NODE, "node is not installed on this box")
class StartUploadBoxCarriesNothingOverAFlag(unittest.TestCase):
    """The Start the upload now box is drawn ticked only while Mark for upload is the chosen decision."""

    REVIEW = HERE.parent / "static" / "vt_review.js"
    DRAW = """var ids = {initials: "i", report: "r", choice: "c", instructions: "n", startUpload: "s"};
      var d = {state: "review", decisions: ["upload", "return", "restart", "scratch"], psx: "/x/MRS_T2_2023_2024.psx", left_out: %s};
      var html = h.formHtml(d, {report: "", instructions: "", decision: %s, startUpload: true}, ids, "", null);
      return /data-review-field="start_upload"[^>]* checked/.test(html);"""

    def draw(self, left_out: str, decision: str) -> object:
        script = ("const h = require(" + json.dumps(str(self.REVIEW)) + ");\n"
                  "const out = (function () {\n" + self.DRAW % (left_out, decision) + "\n})();\n"
                  "process.stdout.write(JSON.stringify(out));\n")
        done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr[-1500:])
        return json.loads(done.stdout)

    def test_a_tick_kept_in_the_draft_is_not_drawn_while_a_flag_stands(self):
        flagged = '[{label: "MRS_T2_2023ann", kind: "flagged", text: "x", by: "MG", at: ""}]'
        self.assertFalse(self.draw(flagged, '"upload"'))

    def test_a_tick_kept_in_the_draft_is_not_drawn_after_the_flag_clears_with_no_decision(self):
        self.assertFalse(self.draw("[]", '""'))

    def test_the_tick_is_drawn_when_upload_is_chosen_and_nothing_holds_it(self):
        self.assertTrue(self.draw("[]", '"upload"'))


if __name__ == "__main__":
    unittest.main()
