"""
Module:  tests/test_panel_review_fixes.py
Purpose: Pins the six fixes of the review of the new places wording
         (D1 to D6) and the review's eleven trimmed tooltips: no tooltip
         types a folder the places settings own, the Stores tab is true at
         either switch position, the Shelf copy glyph keeps the desktop's own
         field tip (with its warning when nas.yaml gives no Shelf), the upload
         confirmation is true for a build on the Shelf and for one in the
         working store, the clean pane names the driver and the old stage
         folder, and a field's "?" glyph never sits alone on a line.
Inputs:  the panel templates, static scripts and sheets, voyagertools.views
         and voyagertools.stores_pane; node and headless Chrome for the
         script and layout tests.
Outputs: unittest results; Chrome writes only its own throwaway profile.

Run from the clone root:
    python -m unittest tests.test_panel_review_fixes
"""
from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLONE = Path(__file__).resolve().parent.parent
if str(CLONE) not in sys.path:
    sys.path.insert(0, str(CLONE))
from voyagertools import stores_pane  # noqa: E402

TEMPLATES = CLONE / "templates" / "voyager_tools"
STATIC = CLONE / "static"
NODE = shutil.which("node")
CHROME = "/usr/bin/google-chrome"
NODE_TIMEOUT_S = 30
CHROME_TIMEOUT_S = 90
# Widths, in px, of a settings label column swept by the layout test: wide
# enough to hold each label on one line, narrow enough to wrap it twice.
LAYOUT_WIDTHS = range(90, 260)
# Pixels the glyph's middle may sit outside the label's last line box.
LINE_SLACK_PX = 1

CLEAN_GLYPH = ("VICARIUS lists each Voyager 1 processing folder left in the old stage folder "
               "(defaults.workbench_root in the driver's config/nas.yaml) and offers it for deletion only when its "
               "registry rows place the transect on the Shelf and the Shelf copy matches it file for file by name "
               "and size. Each Voyager 1 folder of a batch on the new places is compared with its working copy "
               "instead. The scan never reads the edit benches, the VIGIL stage or the transfer ledger.")
STORES_TAB = ("Show the shared folders that hold working copies, finished seasons and products, their room, add a "
              "place, and switch new batches to the new places. VICARIUS takes the server folders of every batch on "
              "the new places from these stores, never from the Shelf folder of Driver settings.")
SHELF_GLYPH = ("The Shelf is the server folder where builds made on the old places sit; the account driver_svc may "
               "rename and write inside it.")
NO_STAGE = "No old stage folder is configured in the driver's config/nas.yaml (defaults.workbench_root)."
WORKING_LINE = "A build in the working store goes back over its working copy, whatever the Shelf copy setting says."
TRIMS = {
    "panel.html": [
        "Show the Voyager 1 and Voyager 2 run switches, the defaults for deleting each finished transect's local "
        "copy and the Voyager 2 space estimates, and change them.",
        "Show every copy left in the old stage folders and the Voyager 1 stage of the new places with its Shelf "
        "or working copy check, and delete the copies that may go.",
        CLEAN_GLYPH,
        "Scan the old stage folders and the Voyager 1 stage of the new places for processing folders, and "
        "compare each to its Shelf copy or working copy on the server. VICARIUS lists every difference and offers "
        "Delete only when the two copies match.",
        "A rewind takes one timepoint back to before step 1 (the Metashape reconstruction) or step 0 (the frame "
        "extraction), moving its report and frames into the processing folder's _rewind/<stamp>/ folder, taking "
        "its chunk out of the shared project and resetting its status.csv and registry cells with one event each; "
        "VICARIUS refuses while the row is processing, under manual edit, in an unfinished manual edit project, or "
        "while its folder is on the server. The Before Voyager 2 target acts on the whole transect: VICARIUS "
        "renames its Shelf output folder with _voy2_archive_ and a stamp, deletes nothing, and clears the step 2 "
        "cells and Voyager 2 facts of every timepoint with a result.",
    ],
    "panes_settings.html": [SHELF_GLYPH],
    "panes_v1runs.html": [
        "The Shelf is the server folder this batch, started on the old places, deposits each finished transect "
        "into. The driver applies a change to the turns not yet deposited and refuses it while a deposit is in "
        "progress.",
    ],
}


def text(path: Path) -> str:
    """The file's text, with HTML entities decoded so a pinned sentence reads as a person sees it."""
    return html.unescape(path.read_text(encoding="utf-8"))


def titles(path: Path) -> list[str]:
    """Every title attribute of a template, entities decoded."""
    return [html.unescape(t) for t in re.findall(r'title="([^"]*)"', path.read_text(encoding="utf-8"))]


def node(script: Path, body: str):
    """Run `body` under node with the script's exported helpers as `h`; the JSON it returns."""
    source = ("const h = require(" + json.dumps(str(script)) + ");\n"
              "const out = (function () {\n" + body + "\n})();\nprocess.stdout.write(JSON.stringify(out));\n")
    done = subprocess.run([NODE, "-e", source], capture_output=True, text=True, timeout=NODE_TIMEOUT_S)
    if done.returncode != 0:
        raise AssertionError("node failed: " + done.stderr[-1500:])
    return json.loads(done.stdout)


class D1NoTypedLocalFolder(unittest.TestCase):
    """D1: a tooltip never types a folder that the places settings own."""

    def test_the_clean_glyph_names_the_stores_pane_not_a_tear_folder(self):
        self.assertIn(CLEAN_GLYPH, titles(TEMPLATES / "panel.html"))

    def test_no_panel_tooltip_types_a_tear_folder(self):
        for path in sorted(TEMPLATES.glob("*.html")):
            for title in titles(path):
                self.assertNotIn("/mnt/tear", title, path.name)


class D2StoresTabTrueAtEitherSwitch(unittest.TestCase):
    """D2: the Stores tab speaks of batches on the new places, not of every new batch."""

    def test_the_tab_tip(self):
        self.assertEqual(stores_pane.PANE["tip"], STORES_TAB)


class D3ShelfGlyphKeepsTheDesktopTip(unittest.TestCase):
    """D3: one source for the Shelf copy glyph, the desktop's field tip with its unreadable warning."""

    def test_the_glyph_reads_the_field_tip_again(self):
        script = (STATIC / "vt_settings.js").read_text(encoding="utf-8")
        self.assertIn('if (glyph && field && field.tip) glyph.setAttribute("title", field.tip);', script)
        self.assertNotIn("shelfGlyphTip", script)

    def test_the_page_starts_on_the_old_places_sentence(self):
        self.assertIn(SHELF_GLYPH, titles(TEMPLATES / "panes_settings.html"))


@unittest.skipUnless(NODE, "node is not installed on this box")
class D4UploadPlanTrueForEachKind(unittest.TestCase):
    """D4: each Shelf clause says it holds for a build on the Shelf; one line covers the working store."""

    ITEM = {"site": "BIT", "site_name": "Buck Island", "transect": "T3", "psx": "BIT_T3.psx",
            "processing_folder": "BIT_T3_3D"}

    def plan(self, items, archive):
        return node(STATIC / "vt_uploads.js",
                    "return h.uploadPlanLines(" + json.dumps(items) + ", " + json.dumps(archive) + ");")

    def test_archive_mode(self):
        lines = self.plan([self.ITEM], True)
        self.assertEqual(lines[0], "Upload 1 transect to the server, one after another:")
        self.assertEqual(lines[1], "Buck Island (BIT) T3 (BIT_T3.psx): if its build is on the Shelf, the Shelf folder "
                                   "BIT_T3_3D is renamed to BIT_T3_3D_voy1_archive (or a name with the edit round "
                                   "when an earlier archive holds that one) and kept, then the edit goes up as "
                                   "BIT_T3_3D.")
        self.assertEqual(lines[2:], [WORKING_LINE])

    def test_overwrite_unread_and_pinned_modes(self):
        pinned = dict(self.ITEM, site="LBH", site_name="", transect="T2", psx="LBH_T2.psx",
                      processing_folder="LBH_T2_3D", shelf_mode="overwrite")
        lines = self.plan([self.ITEM, pinned], False)
        self.assertEqual(lines[1], "Buck Island (BIT) T3 (BIT_T3.psx): if its build is on the Shelf, the edit "
                                   "replaces the Shelf folder BIT_T3_3D, and files the edit removed are deleted there.")
        self.assertEqual(lines[2], "LBH T2 (LBH_T2.psx): if its build is on the Shelf, its first upload attempt "
                                   "began to overwrite the Shelf folder LBH_T2_3D, so the edit replaces it in "
                                   "overwrite mode and files the edit removed are deleted there.")
        self.assertEqual(lines[3:], [WORKING_LINE])
        unread = self.plan([self.ITEM], None)
        self.assertEqual(unread[1], "Buck Island (BIT) T3 (BIT_T3.psx): if its build is on the Shelf, the Shelf copy "
                                    "is archived or overwritten as the Shelf copy setting says when the upload starts.")

    def test_the_working_store_line_comes_once_and_last(self):
        lines = self.plan([self.ITEM, self.ITEM, self.ITEM], True)
        self.assertEqual(lines.count(WORKING_LINE), 1)
        self.assertEqual(lines[-1], WORKING_LINE)
        for line in lines[1:-1]:
            self.assertIn(": if its build is on the Shelf, ", line)


class D5CleanScanNamesTheDriver(unittest.TestCase):
    """D5: the clean scan's empty-configuration line names the driver and the old stage folder."""

    def test_the_problem_line(self):
        source = (CLONE / "voyagertools" / "views.py").read_text(encoding="utf-8")
        joined = re.sub(r'"\s+"', "", source)   # adjacent string literals read as one
        self.assertIn(json.dumps(NO_STAGE), joined)
        self.assertNotIn("No Workbench root is configured in the Carousel's nas.yaml.", joined)


class TrimmedTooltips(unittest.TestCase):
    """The review's trims, applied verbatim to the panel templates (the Stores tab is D2)."""

    def test_each_trim_is_applied_verbatim(self):
        for name, tips in TRIMS.items():
            found = titles(TEMPLATES / name)
            for tip in tips:
                self.assertIn(tip, found, name)


@unittest.skipUnless(NODE and Path(CHROME).exists(), "node or Chrome is not installed on this box")
class D6GlyphKeepsToItsLastWord(unittest.TestCase):
    """D6: at every column width the "?" glyph sits on the line of its label's last word."""

    LABELS = ["Delete the local build", "Markers per chunk", "Edit bench default", "Shelf folder (older batches)"]

    def rows(self) -> str:
        fields = [{"key": "k%d" % i, "label": label, "type": "boolean" if i % 2 else "number", "tip": "Tip."}
                  for i, label in enumerate(self.LABELS)]
        fields.append({"key": "c", "label": "Shelf copy choice", "type": "choice", "tip": "Tip.",
                       "options": [{"value": True, "label": "Archive", "tip": "Archive it."}]})
        return node(STATIC / "vt_settings.js", "return h.fieldsHtml('t', " + json.dumps(fields) + ", {});")

    def test_no_glyph_is_left_alone_on_a_line(self):
        sheets = "".join('<link rel="stylesheet" href="%s">' % (STATIC / css).as_uri()
                         for css in ("vicarius_workflow.css", "vicarius_roles.css", "voyager_tools.css"))
        probe = ("<script>(function(){var bad=[];var widths=" + json.dumps(list(LAYOUT_WIDTHS)) + ";"
                 "var box=document.getElementById('box');widths.forEach(function(w){box.style.width=w+'px';"
                 "document.querySelectorAll('.vt-dt-flow').forEach(function(flow){"
                 "var name=flow.firstElementChild,glyph=flow.querySelector('.tip');"
                 "var rects=name.getClientRects();var last=rects[rects.length-1];var g=glyph.getBoundingClientRect();"
                 "var mid=(g.top+g.bottom)/2;if(mid<last.top-" + str(LINE_SLACK_PX) + "||mid>last.bottom+"
                 + str(LINE_SLACK_PX) + ")bad.push(w+' '+name.textContent);});});"
                 "document.getElementById('out').textContent=JSON.stringify(bad);})();</script>")
        page = ('<!doctype html><html><head><meta charset="utf-8">' + sheets + '</head><body>'
                '<div class="voyager-tools"><div class="vt-fields" id="box">' + self.rows() + '</div></div>'
                '<pre id="out">pending</pre>' + probe + '</body></html>')
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "rows.html"
            path.write_text(page, encoding="utf-8")
            done = subprocess.run([CHROME, "--headless=new", "--no-sandbox", "--disable-gpu",
                                   "--allow-file-access-from-files", "--user-data-dir=" + str(Path(work) / "p"),
                                   "--window-size=1280,900", "--dump-dom", path.as_uri()],
                                  capture_output=True, text=True, timeout=CHROME_TIMEOUT_S)
        found = re.search(r'<pre id="out">(.*?)</pre>', done.stdout, re.S)
        self.assertIsNotNone(found, done.stderr[-1500:])
        self.assertEqual(html.unescape(found.group(1)), "[]")


if __name__ == "__main__":
    unittest.main()
