#!/usr/bin/env python3
"""
Module: tests/test_panel_new_places.py
Purpose: Pins the words of the Atlas control panel that name a storage
         place, now that every new 3D batch works on the new places (local
         work under /mnt/tear/3d/processing, working copies in the working
         store on the server, set in the Stores pane): no label, tooltip or
         message calls this machine's folder the Workbench where a new batch
         works elsewhere; the Shelf copy setting says it governs only builds
         on the Shelf; the batch Shelf box is hidden, and the batch line
         names the working store, for a batch on the new places; the batch
         model carries the batch's recorded layout and working store places.
Inputs:  the clone's templates and static scripts; node for the pure helpers.
Outputs: unittest results.

Run from the clone root:
    /usr/bin/python3 -m unittest tests.test_panel_new_places -v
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
from types import SimpleNamespace

CLONE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CLONE))

from voyagertools import stores_pane, v1runs  # noqa: E402

TEMPLATES = CLONE / "templates" / "voyager_tools"
STATIC = CLONE / "static"
NODE = shutil.which("node")
HOSTILE = '<img src=x onerror="alert(1)">'
NODE_TIMEOUT_S = 30


def text(path: Path) -> str:
    """The file's text, with HTML entities decoded so a pinned sentence reads as a person sees it."""
    return html.unescape(path.read_text(encoding="utf-8"))


def node(script: Path, body: str):
    """Run `body` under node with the script's exported helpers as `h`; the JSON it returns."""
    source = ("const h = require(" + json.dumps(str(script)) + ");\n"
              "const out = (function () {\n" + body + "\n})();\nprocess.stdout.write(JSON.stringify(out));\n")
    done = subprocess.run([NODE, "-e", source], capture_output=True, text=True, timeout=NODE_TIMEOUT_S)
    if done.returncode != 0:
        raise AssertionError("node failed: " + done.stderr[-1500:])
    return json.loads(done.stdout)


class PanelTabs(unittest.TestCase):
    """The tab list of templates/voyager_tools/panel.html."""

    def setUp(self):
        self.page = text(TEMPLATES / "panel.html")

    def test_the_clean_tab_names_the_old_stage_folders(self):
        self.assertIn(">Clean old stage folders</button>", self.page)
        self.assertIn('title="Show every copy left in the old stage folders on the rip drive with its Shelf check, '
                      'and delete the copies that may go."', self.page)
        self.assertNotIn(">Clean workbench<", self.page)

    def test_the_driver_settings_tab_names_this_machine_and_the_server(self):
        self.assertIn("Show the free space every copy to this machine and to the server must leave, the Shelf folder "
                      "older batches use and the video time limit the driver reads, and change them.", self.page)

    def test_the_shelf_copy_tab_says_it_governs_builds_on_the_shelf(self):
        self.assertIn("Show whether the upload of an edited build on the Shelf archives or overwrites its Shelf copy, "
                      "and change it.", self.page)

    def test_the_run_settings_and_batch_tabs_drop_the_workbench(self):
        self.assertIn("Show the switch in front of real Voyager 1 batches and the default for deleting a finished "
                      "transect from this machine, and change them.", self.page)
        self.assertIn("reorder the queue, and change the Shelf folder of a batch on the old places.", self.page)

    def test_no_tab_title_names_the_workbench(self):
        tabs = re.findall(r'<button type="button" class="vt-tab"[^>]*>', self.page)
        self.assertTrue(tabs)
        for tab in tabs:
            self.assertNotIn("Workbench", tab)


class CleanPane(unittest.TestCase):
    """The clean pane of panel.html and its script lines in static/voyager_tools.js."""

    def setUp(self):
        self.page = text(TEMPLATES / "panel.html")
        self.script = (STATIC / "voyager_tools.js").read_text(encoding="utf-8")

    def test_the_heading_glyph_and_button_name_the_old_stage_folders(self):
        self.assertIn('<h2 id="vt-workbench-h">Clean old stage folders</h2>', self.page)
        self.assertIn("A batch on the new places works under /mnt/tear/3d/processing on the tear drive, which this "
                      "scan never reads.", self.page)
        self.assertIn(">Scan old stage folders</button>", self.page)
        self.assertNotIn("Scan the Workbench", self.page)
        self.assertNotIn("The Workbench is the local folder", self.page)

    def test_the_script_lines_name_the_old_stage_folders(self):
        for line in ("Scanning the old stage folders and asking the Shelf for the listing of each folder...",
                     '"Old stage folders: "', "No old stage folder is configured.",
                     "No processing folder in the old stage folders.",
                     "Press Scan old stage folders to list them and compare each to the Shelf."):
            self.assertIn(line, self.script)
        for old in ("Scanning the Workbench", "Workbench roots:", "under the Workbench roots",
                    "Press Scan the Workbench", "No Workbench root configured."):
            self.assertNotIn(old, self.script)

    def test_the_cancel_line_puts_rows_back_with_their_server_location(self):
        self.assertIn("VICARIUS puts each row still at editing back to awaiting with its location on the server. ",
                      self.script)
        self.assertIn("returns each of its rows still at editing to awaiting with its location on the server",
                      self.page)


class DeletedRowWords(unittest.TestCase):
    """The delete row tooltip in panel.html and static/vt_edit_rows.js."""

    def test_both_say_the_server_and_this_machine(self):
        page = text(TEMPLATES / "panel.html")
        self.assertIn("output on the server and on this machine exactly where it is.", page)
        script = text(STATIC / "vt_edit_rows.js")
        self.assertIn('output on the " +\n        "server and on this machine stays exactly where it is."', script)
        for body in (page, script):
            self.assertNotIn("NAS and the workbench", body)


class ShelfCopyPane(unittest.TestCase):
    """The Shelf copy pane of panes_settings.html and its glyph in static/vt_settings.js."""

    def test_the_glyph_says_what_the_setting_still_governs(self):
        page = text(TEMPLATES / "panes_settings.html")
        self.assertIn("The Shelf is the server folder where builds made before the new places sit; the account "
                      "driver_svc may rename and write inside it.", page)
        self.assertNotIn("The Shelf is the NAS folder where finished reconstructions wait.", page)

    def test_the_pane_says_in_a_line_which_builds_it_governs(self):
        page = text(TEMPLATES / "panes_settings.html")
        self.assertIn('<p class="vt-line" data-vt="shelf-scope">Only builds on the Shelf follow this setting; an edit '
                      'of a build in the working store goes back over its working copy.</p>', page)

    def test_the_run_settings_glyph_drops_the_workbench(self):
        page = text(TEMPLATES / "panes_settings.html")
        self.assertIn("the defaults for deleting a finished transect from this machine pre-tick one box", page)
        self.assertNotIn("Workbench removal defaults", page)

    @unittest.skipUnless(NODE, "node is not installed on this box")
    def test_the_glyph_tip_names_the_shelf_folder(self):
        tip = node(STATIC / "vt_settings.js", "return h.shelfGlyphTip('/volume5/Archive10_20TB/driver_deposits');")
        self.assertEqual(tip, "The Shelf is the server folder /volume5/Archive10_20TB/driver_deposits where builds "
                              "made before the new places sit; the account driver_svc may rename and write inside it.")

    @unittest.skipUnless(NODE, "node is not installed on this box")
    def test_the_glyph_tip_without_a_folder_and_with_garbage(self):
        bare = node(STATIC / "vt_settings.js", "return [h.shelfGlyphTip(''), h.shelfGlyphTip(null), "
                                                "h.shelfGlyphTip({a: 1})];")
        expected = ("The Shelf is the server folder where builds made before the new places sit; the account "
                    "driver_svc may rename and write inside it.")
        self.assertEqual(bare, [expected, expected, expected])

    def test_the_field_tip_names_a_build_on_the_shelf(self):
        script = (STATIC / "vt_settings.js").read_text(encoding="utf-8")
        self.assertIn("Pick whether the upload of an edited build on the Shelf keeps the pre-edit Shelf folder or "
                      "replaces it;", script)


class BatchPane(unittest.TestCase):
    """The Voyager 1 batch pane: panes_v1runs.html and static/vt_v1runs.js."""

    def test_the_template_names_this_machine_and_an_older_batch(self):
        page = text(TEMPLATES / "panes_v1runs.html")
        self.assertIn("returns its videos to the Archive and deletes its folder on this machine", page)
        self.assertIn("Shelf folder of this older batch", page)
        self.assertIn("a batch on the new places deposits into the working store the Stores pane names", page)
        self.assertNotIn("Workbench", page)

    def test_the_script_flush_lines_name_this_machine(self):
        script = (STATIC / "vt_v1runs.js").read_text(encoding="utf-8")
        for line in ("deletes its folder on this machine. This cannot be undone.",
                     "deleting its copy on this machine."):
            self.assertIn(line, script)
        self.assertNotIn("Workbench folder", script)
        self.assertNotIn("Workbench copy", script)

    @unittest.skipUnless(NODE, "node is not installed on this box")
    def test_the_flush_preview_names_the_folder_on_this_machine(self):
        items = node(STATIC / "vt_v1runs.js",
                     "return [h.previewItems({folder: '/mnt/tear/3d/processing/voyager1/b/HBE_T1', "
                     "folder_bytes: 2e9, rows: []}), h.previewItems({rows: []})];")
        folders = [next(i["text"] for i in group if i["kind"] == "folder") for group in items]
        self.assertEqual(folders, ["The folder /mnt/tear/3d/processing/voyager1/b/HBE_T1 on this machine (2 GB) "
                                   "is deleted.", "There is no folder on this machine to delete."])

    @unittest.skipUnless(NODE, "node is not installed on this box")
    def test_a_new_places_batch_shows_its_working_store_and_no_shelf_box(self):
        out = node(STATIC / "vt_v1runs.js",
                   "var b = {batch_id: 'b2', status: 'running', role: 'role-in-progress', shelf_root: '/v/old', "
                   "layout_version: 2, working_places: ['tcrmp_3d_working']};"
                   "return [h.batchHtml(b), h.shelfBoxShown(b)];")
        self.assertIn("Working store", out[0])
        self.assertIn("tcrmp_3d_working", out[0])
        self.assertNotIn("Shelf folder", out[0])
        self.assertNotIn("/v/old", out[0])
        self.assertFalse(out[1])

    @unittest.skipUnless(NODE, "node is not installed on this box")
    def test_an_old_places_batch_keeps_its_shelf_line_and_box(self):
        out = node(STATIC / "vt_v1runs.js",
                   "var b = {batch_id: 'b1', status: 'running', role: 'role-in-progress', shelf_root: '/v/old', "
                   "layout_version: 1, working_places: []};"
                   "return [h.batchHtml(b), h.shelfBoxShown(b), h.shelfBoxShown(null)];")
        self.assertIn("Shelf folder", out[0])
        self.assertIn("/v/old", out[0])
        self.assertEqual(out[1:], [True, False])

    @unittest.skipUnless(NODE, "node is not installed on this box")
    def test_a_new_places_batch_with_no_place_names_and_hostile_names(self):
        out = node(STATIC / "vt_v1runs.js",
                   "return [h.batchHtml({batch_id: 'b', status: 's', role: 'r', layout_version: 2, "
                   "working_places: []}), h.batchHtml({batch_id: 'b', status: 's', role: 'r', layout_version: 2, "
                   "working_places: " + json.dumps([HOSTILE]) + "})];")
        self.assertIn("Working store", out[0])
        self.assertIn("not reported", out[0])
        self.assertNotIn("<img", out[1])
        self.assertIn("&lt;img", out[1])


class BatchModel(unittest.TestCase):
    """voyagertools/v1runs.py carries the batch's recorded layout and working store places."""

    def model(self, **batch):
        """The pane model of a one-turn batch with the given batch fields."""
        base = {"batch_id": "b", "status": "running", "shelf_root": "/v/old",
                "turns": [{"id": 1, "status": "pending", "type": "tcrmp3d", "select": {"ids": ["HBE_T1_2023ann"]}}]}
        base.update(batch)
        return v1runs.build_model({"batch": base}, lambda code: code)["batch"]

    def test_a_new_places_batch_carries_layout_two_and_its_working_places(self):
        line = self.model(layout_version=2, store_plan={"working": ["tcrmp_3d_working"], "finished": [],
                                                        "products": ["archive10_20tb"]})
        self.assertEqual(line["layout_version"], 2)
        self.assertEqual(line["working_places"], ["tcrmp_3d_working"])

    def test_an_old_record_reads_layout_one_with_no_places(self):
        line = self.model()
        self.assertEqual(line["layout_version"], 1)
        self.assertEqual(line["working_places"], [])

    def test_malformed_layout_and_plan_fields_fall_back_safely(self):
        for layout, plan in (("2", None), (True, "plan"), (None, {"working": "tcrmp_3d_working"}),
                             (3, {"working": [None, 7, "x" * 900]})):
            line = self.model(layout_version=layout, store_plan=plan)
            self.assertIn(line["layout_version"], (1, 2))
            self.assertIsInstance(line["working_places"], list)
            for name in line["working_places"]:
                self.assertIsInstance(name, str)
                self.assertLessEqual(len(name), v1runs.MAX_TEXT_CHARS)
        self.assertEqual(self.model(layout_version=True)["layout_version"], 1)

    def test_a_place_resolves_to_its_share_and_an_unknown_place_keeps_its_name(self):
        base = {"batch_id": "b", "status": "running", "layout_version": 2, "turns": [],
                "store_plan": {"working": ["tcrmp_3d_working", "spare_working"]}}
        shares = {"tcrmp_3d_working": "TCRMP_3D_working"}
        line = v1runs.build_model({"batch": base}, lambda c: c, shares.get)["batch"]
        self.assertEqual(line["working_places"], ["TCRMP_3D_working", "spare_working"])

    def test_a_resolver_that_fails_or_answers_garbage_keeps_the_place_name(self):
        base = {"batch_id": "b", "status": "running", "layout_version": 2, "turns": [],
                "store_plan": {"working": ["tcrmp_3d_working"]}}
        for resolver in (lambda n: None, lambda n: {"x": 1}, lambda n: "", lambda n: "a\x00" + "b" * 900):
            names = v1runs.build_model({"batch": base}, lambda c: c, resolver)["batch"]["working_places"]
            self.assertEqual(len(names), 1)
            self.assertLessEqual(len(names[0]), v1runs.MAX_PLACE_CHARS)
            self.assertNotIn("\x00", names[0])


class PlaceShareSeam(unittest.TestCase):
    """voyagertools/views.py resolves a place name to its share through the path library, or answers ""."""

    def setUp(self):
        from voyagertools import views
        self.views = views
        self.saved = views._layout_module

    def tearDown(self):
        self.views._layout_module = self.saved

    def fake_layout(self, places, fail=None):
        """A stand-in path library whose settings hold `places` (name -> share)."""
        class LayoutError(ValueError):
            pass

        def load_settings():
            if fail == "layout":
                raise LayoutError("The places settings file is format 1.")
            if fail is not None:
                raise fail
            return SimpleNamespace(places=places)

        def place_named(settings, name):
            if name not in settings.places:
                raise LayoutError(f"no place {name}")
            return SimpleNamespace(name=name, share=settings.places[name])
        return SimpleNamespace(LayoutError=LayoutError, load_settings=load_settings, place_named=place_named)

    def test_the_default_resolver_answers_the_share(self):
        self.views._layout_module = lambda: self.fake_layout({"tcrmp_3d_working": "TCRMP_3D_working"})
        self.assertEqual(self.views._place_share_default("tcrmp_3d_working"), "TCRMP_3D_working")
        self.assertEqual(self.views._place_share_default("unknown"), "")

    def test_the_default_resolver_answers_blank_when_the_settings_do_not_read(self):
        self.views._layout_module = lambda: self.fake_layout({}, fail="layout")
        self.assertEqual(self.views._place_share_default("tcrmp_3d_working"), "")
        self.views._layout_module = lambda: self.fake_layout({}, fail=OSError("gone"))
        self.assertEqual(self.views._place_share_default("tcrmp_3d_working"), "")
        self.assertEqual(self.views._place_share_default(None), "")


class ManualEditWords(unittest.TestCase):
    """The manual edit review and upload words: an edit goes back to the server, the working store or the Shelf."""

    def test_the_review_words_say_the_server(self):
        script = (STATIC / "vt_review.js").read_text(encoding="utf-8")
        for line in ('uploading: "uploading to the server"', "Mark for upload queues the transect for the server",
                     "Start over pulls a fresh copy from the server", "start uploading the transect to the server",
                     "pull a fresh copy from the server now.", '(source || "the server")'):
            self.assertIn(line, script)
        self.assertNotIn("to the Shelf", script)
        self.assertNotIn("from the Shelf", script)

    def test_the_upload_words_say_the_server(self):
        script = (STATIC / "vt_uploads.js").read_text(encoding="utf-8")
        self.assertIn('" to the server, one after another:"', script)
        self.assertIn('title: "Upload to the server"', script)
        page = text(TEMPLATES / "panes_manual_edit.html")
        self.assertIn("from the edit bench to the server one after another", page)
        self.assertIn("what happens to its server copy", page)
        self.assertNotIn("to the Shelf", page)


class StoresPane(unittest.TestCase):
    """The Stores pane names this machine's places beside the server stores and says the old places, not today's."""

    @staticmethod
    def place(name, group, root, kind="local", status="active", reserve_gb=200):
        """A stand-in for one layout3d Place."""
        return SimpleNamespace(name=name, group=group, root=root, kind=kind, status=status, reserve_gb=reserve_gb)

    def test_local_places_lists_only_the_local_section_in_file_order(self):
        settings = SimpleNamespace(places=(
            self.place("tear_processing", "local", "/mnt/tear/3d/processing"),
            self.place("tcrmp_3d_working", "places", "/volume1/TCRMP_3D_working", kind="server"),
            self.place("tear_analysis", "local", "/mnt/tear/3d/analysis", reserve_gb=150),
            self.place("old_shelf", "old_places", "/volume5/Archive10_20TB/driver_deposits", kind="server")))
        self.assertEqual(stores_pane.local_places(settings), [
            {"name": "tear_processing", "root": "/mnt/tear/3d/processing", "status": "active", "reserve_gb": 200},
            {"name": "tear_analysis", "root": "/mnt/tear/3d/analysis", "status": "active", "reserve_gb": 150}])

    def test_local_places_of_settings_without_any(self):
        self.assertEqual(stores_pane.local_places(SimpleNamespace(places=())), [])
        self.assertEqual(stores_pane.local_places(SimpleNamespace(places=(
            self.place("x", "places", "/volume1/x", kind="server"),))), [])

    @unittest.skipUnless(NODE, "node is not installed on this box")
    def test_the_local_line_names_each_root_and_escapes_hostile_text(self):
        out = node(STATIC / "vt_stores.js",
                   "return [h.localLine([{name: 'tear_processing', root: '/mnt/tear/3d/processing'}, "
                   "{name: 'tear_analysis', root: '/mnt/tear/3d/analysis'}]), h.localLine([]), h.localLine(null), "
                   "h.localLine([{name: 'odd', root: " + json.dumps(HOSTILE) + "}])];")
        self.assertEqual(out[0], "On this machine, a batch on the new places builds and edits in "
                                 "/mnt/tear/3d/processing and analyses in /mnt/tear/3d/analysis.")
        self.assertEqual(out[1:3], ["", ""])
        self.assertIn("odd", out[3])
        self.assertIn(HOSTILE, out[3])   # a text line: the pane writes it with textContent, never innerHTML

    def test_the_pane_writes_the_local_line_as_text(self):
        script = (STATIC / "vt_stores.js").read_text(encoding="utf-8")
        self.assertIn("el.localLine.textContent = data.settings_error ? \"\" : localLine(data.local);", script)
        self.assertIn('data-vt="st-local-line"', text(TEMPLATES / "panes_stores.html"))

    def test_the_switch_words_say_the_old_places(self):
        for path in (STATIC / "vt_stores.js", CLONE / "voyagertools" / "stores_pane.py"):
            body = path.read_text(encoding="utf-8")
            self.assertNotIn("today's places", body, path.name)
        self.assertIn('"New batches use the old places."', (STATIC / "vt_stores.js").read_text(encoding="utf-8"))

    def test_the_tab_says_new_batches_take_their_server_folders_here(self):
        self.assertIn("VICARIUS takes the server folders of every new batch from here, never from the Shelf folder "
                      "of Driver settings.", stores_pane.PANE["tip"])


if __name__ == "__main__":
    unittest.main()
