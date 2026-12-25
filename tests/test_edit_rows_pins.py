#!/usr/bin/env python3
"""
Module: tests/test_edit_rows_pins.py
Purpose: Pins the Edit rows pane (static/vt_edit_rows.js and its section of
         templates/voyager_tools/panel.html): the pure helpers under node
         (escaping of hostile text, the season word, the found-row
         confirmation sentence, the rename dialog's warning sentences, the
         POST body shape) and static guards (one IIFE that registers the
         pane, no server string reaching innerHTML unescaped, every data-vt
         hook the script reads exists in the template, a tooltip on every
         field, the pane in the tab list and its script in the load list).
Inputs:  the clone's static and template files; node.
Outputs: unittest results.

Run from the clone root:
    /usr/bin/python3 -m unittest tests.test_edit_rows_pins -v
"""
from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

CLONE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CLONE))
SCRIPT = CLONE / "static" / "vt_edit_rows.js"
PANEL = CLONE / "templates" / "voyager_tools" / "panel.html"
NODE = shutil.which("node")
HOSTILE = '<img src=x onerror="alert(1)">\'"&<script>'


def run_node(body: str):
    """Run a snippet under node with the helpers as `h`; the JSON it returns."""
    script = ("const h = require(" + json.dumps(str(SCRIPT)) + ");\n"
              "const out = (function () {\n" + body + "\n})();\nprocess.stdout.write(JSON.stringify(out));\n")
    done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30)
    if done.returncode != 0:
        raise AssertionError("node failed: " + done.stderr[-1500:])
    return json.loads(done.stdout)


@unittest.skipUnless(NODE, "node is not installed on this box")
class PureHelpers(unittest.TestCase):
    def test_esc_escapes_every_hostile_character(self):
        out = run_node("return h.esc(" + json.dumps(HOSTILE) + ");")
        self.assertNotIn("<", out)
        self.assertNotIn(">", out)
        self.assertNotIn('"', out)
        self.assertIn("&lt;img", out)

    def test_esc_of_null_and_undefined_is_blank(self):
        self.assertEqual(run_node("return [h.esc(null), h.esc(undefined), h.esc(0)];"), ["", "", "0"])

    def test_season_word_matches_the_atlas_matrix_wording(self):
        self.assertEqual(run_node('return [h.seasonWord("_pbl"), h.seasonWord("ann"), h.seasonWord(""), '
                                  'h.seasonWord("bogus")];'),
                          ["Post bleaching", "Annual", "", "bogus"])

    def test_row_found_line_with_a_resolved_site_name(self):
        row = {"site": "MRS", "site_name": "Meri Shoal", "transect": "T1", "year": "2023", "season_token": "ann"}
        out = run_node("return h.rowFoundLine(" + json.dumps(row) + ");")
        self.assertEqual(out, "Meri Shoal (MRS) transect T1, 2023 Annual.")

    def test_row_found_line_falls_back_to_the_bare_code_and_drops_the_season_when_blank(self):
        row = {"site": "LBH", "site_name": "", "transect": "T2", "year": "2025", "season_token": ""}
        out = run_node("return h.rowFoundLine(" + json.dumps(row) + ");")
        self.assertEqual(out, "LBH transect T2, 2025.")

    def test_row_found_line_of_a_falsy_row_is_blank(self):
        self.assertEqual(run_node("return [h.rowFoundLine(null), h.rowFoundLine(undefined)];"), ["", ""])

    def test_rename_confirm_lines_name_both_ids_and_the_frames_warning(self):
        lines = run_node('return h.renameConfirmLines("MRS_T1_2024ann", "MRS_T1_2025ann");')
        self.assertEqual(len(lines), 3)
        self.assertIn("MRS_T1_2024ann", lines[0])
        self.assertIn("MRS_T1_2025ann", lines[0])
        self.assertIn("frames", lines[1])
        self.assertIn("snapshot", lines[2])

    def test_edit_row_body_shape(self):
        body = run_node('return h.editRowBody("MRS_T1_2023ann", "process", true, "LO");')
        self.assertEqual(body, {"readable_id": "MRS_T1_2023ann", "field": "process", "value": True, "initials": "LO"})

    def test_delete_confirm_lines_name_the_row_and_what_survives(self):
        lines = run_node('return h.deleteConfirmLines("MRS_T1_2024ann");')
        self.assertEqual(len(lines), 3)
        self.assertIn("MRS_T1_2024ann", lines[0])
        self.assertIn("deleted_rows.csv", lines[1])
        self.assertIn("snapshots/_deleted", lines[2])
        self.assertIn("on the server and on this machine", lines[2])

    def test_delete_row_body_shape(self):
        body = run_node('return h.deleteRowBody("MRS_T1_2023ann", "LO");')
        self.assertEqual(body, {"readable_id": "MRS_T1_2023ann", "initials": "LO"})


class StaticGuards(unittest.TestCase):
    def setUp(self):
        self.js = SCRIPT.read_text(encoding="utf-8")
        self.tpl = PANEL.read_text(encoding="utf-8")

    def test_script_is_one_iife_and_registers_the_pane(self):
        self.assertTrue(self.js.lstrip().startswith("/*"))
        self.assertIn("(function () {", self.js)
        self.assertTrue(self.js.rstrip().endswith("})();"))
        self.assertIn('register("editrows"', self.js)

    def test_no_dash_or_emoji_in_the_script(self):
        self.assertNotRegex(self.js, "[–—\U0001F000-\U0001FAFF☀-➿]")

    def test_server_strings_reach_innerhtml_only_through_helpers_that_escape(self):
        matches = re.findall(r"\.textContent\s*=|\.innerHTML\s*=", self.js)
        self.assertTrue(matches, "the pane must set textContent (never raw HTML) for the row state line")
        self.assertNotIn(".innerHTML =", self.js, "every write in this pane is textContent, so nothing needs esc")
        self.assertNotIn("document.write", self.js)
        self.assertNotIn("eval(", self.js)

    def test_every_data_vt_hook_the_script_reads_exists_in_the_panel(self):
        hooks = set(re.findall(r'ctx\.q\("([a-z0-9-]+)"\)', self.js))
        self.assertGreaterEqual(len(hooks), 9)
        for hook in hooks:
            with self.subTest(hook=hook):
                self.assertIn(f'data-vt="{hook}"', self.tpl)

    def test_every_edit_rows_field_has_a_label_and_a_tooltip_glyph(self):
        section = self.tpl[self.tpl.index('id="vt-editrows"'):self.tpl.index('id="vt-workbench"')]
        fields = re.findall(r'<(?:input|textarea|select)\b[^>]*>', section)
        self.assertEqual(len(fields), 3, "readable id, rename, process")
        glyphs = re.findall(r'<button type="button" class="tip" aria-label="[^"]+" title="[^"]+"><span>\?</span></button>',
                            section)
        self.assertEqual(len(glyphs), 4, "readable id, rename, delete, process")
        for field in fields:
            field_id = re.search(r'id="([^"]+)"', field)
            if field_id:
                self.assertIn(f'for="{field_id.group(1)}"', section)

    def test_tooltips_follow_the_platform_sentence_rules(self):
        section = self.tpl[self.tpl.index('id="vt-editrows"'):self.tpl.index('id="vt-workbench"')]
        titles = [html.unescape(t) for t in re.findall(r'title="([^"]+)"', section)]
        self.assertGreaterEqual(len(titles), 4)
        for title in titles:
            with self.subTest(title=title):
                self.assertFalse(title.startswith("You"), "a tooltip never opens with You")
                self.assertTrue(title.endswith("."), "a tooltip is a complete sentence")
                sentences = [s for s in re.split(r"(?<=[.!?])\s+", title) if s]
                self.assertIn(len(sentences), (1, 2, 3))
                self.assertNotRegex(title, r"\b(above|below|this tab|this pane|this page)\b")

    def test_no_prompt_seepage_in_the_pane(self):
        section = self.tpl[self.tpl.index('id="vt-editrows"'):self.tpl.index('id="vt-workbench"')].lower()
        for word in ("as asked", "per the plan", "lauren said", "agent", "reviewer", "todo", "placeholder"):
            self.assertNotIn(word, section)

    def test_the_switch_label_matches_laurens_words_exactly(self):
        self.assertIn(">Voyager 1 processes this timepoint<", self.tpl)

    def test_a_visible_line_explains_the_switch_beyond_its_tooltip(self):
        section = self.tpl[self.tpl.index('id="vt-editrows"'):self.tpl.index('id="vt-workbench"')]
        self.assertIn("Voyager 1 skips this row", section)

    def test_the_pane_is_in_the_tab_list_and_the_script_in_the_load_list(self):
        self.assertIn('data-vt-tab="editrows"', self.tpl)
        self.assertIn('id="vt-editrows"', self.tpl)
        from voyagertools import views
        self.assertIn(views.STATIC_EDIT_ROWS_JS, views.PANEL_SCRIPTS)
        self.assertTrue((CLONE / "static" / views.STATIC_EDIT_ROWS_JS).is_file())
        index_html = (CLONE / "templates" / "voyager_tools" / "index.html").read_text(encoding="utf-8")
        self.assertIn(views.STATIC_EDIT_ROWS_JS, index_html)

    def test_order_editing_is_not_duplicated_here(self):
        section = self.tpl[self.tpl.index('id="vt-editrows"'):self.tpl.index('id="vt-workbench"')]
        self.assertNotIn("data-vt=\"order-", section, "the processing order editor stays on the Atlas edit pane")

    def test_delete_row_sits_beside_rename(self):
        """2026-11-05: the table's own per-row DELETE button moved here,
        next to Rename, the same replacement RENAME itself already had."""
        section = self.tpl[self.tpl.index('id="vt-editrows"'):self.tpl.index('id="vt-workbench"')]
        self.assertIn('data-vt="er-delete-btn"', section)
        self.assertIn(">Delete row<", section)
        self.assertLess(section.index('data-vt="er-rename-btn"'), section.index('data-vt="er-delete-btn"'),
                         "Delete row must follow Rename in the markup")
        self.assertIn("btn-danger", section)

    def test_delete_wired_to_the_delete_route_and_a_confirm_dialog(self):
        self.assertIn('el.deleteBtn.addEventListener("click", remove)', self.js)
        self.assertIn("/api/edit-row/delete", self.js)
        # rename() and remove() each open their own confirmDialog before posting.
        self.assertEqual(self.js.count("ctx.confirmDialog({"), 2)

    def test_pane_tip_mentions_deleting_a_row(self):
        section = self.tpl[self.tpl.index('id="vt-editrows"'):self.tpl.index('id="vt-workbench"')]
        pane_tip = re.search(r'aria-label="About editing rows" title="([^"]+)"', section)
        self.assertIsNotNone(pane_tip)
        self.assertIn("removes the row entirely", html.unescape(pane_tip.group(1)))


if __name__ == "__main__":
    unittest.main()
