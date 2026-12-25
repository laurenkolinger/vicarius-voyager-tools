#!/usr/bin/env python3
"""
Module: tests/test_params_editor_js.py
Purpose: Proves the parameter editor (static/voyager_tools.js, editorKeys)
         shows only the schema keys a loaded version file holds, so a save
         from the editor never invents a value. The case that matters is
         the Voyager 2 schema against the legacy voyagerparams voyager2
         v0.1.0 file, which holds none of the schema's keys: without the
         filter every boolean field would save as false and every text field
         as blank. The real script runs in node with a stub window and
         document, because jsdom is not installed on this box.
Inputs:  the clone's static/voyager_tools.js and voyagertools/params_schema_*.yaml.
Outputs: unittest results; no file is written.

Run from the clone root:
    python3 -m unittest tests.test_params_editor_js -v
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
CLONE = HERE.parent
sys.path.insert(0, str(CLONE))

from voyagertools import paramsstore as ps  # noqa: E402

JS_PATH = CLONE / "static" / "voyager_tools.js"
NODE_TIMEOUT_S = 30

# Loads the real script with a stub window and document, then prints what
# editorKeys returns for the schema and values given on stdin.
HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const context = {
  window: {},
  document: { readyState: "complete", getElementById: () => null, querySelector: () => null,
              addEventListener: () => {} },
};
vm.createContext(context);
vm.runInContext(fs.readFileSync(input.js, "utf8"), context);
const out = context.window.VoyagerTools.editorKeys(input.schema, input.values);
process.stdout.write(JSON.stringify({ paths: out.keys.map((k) => k.path), missing: out.missing }));
"""


def editor_keys(schema: dict, values: dict) -> dict:
    """What editorKeys returns for `schema` and `values`, run in node."""
    payload = json.dumps({"js": str(JS_PATH), "schema": schema, "values": values})
    done = subprocess.run([shutil.which("node"), "-e", HARNESS], input=payload, capture_output=True, text=True,
                          timeout=NODE_TIMEOUT_S)
    if done.returncode != 0:
        raise AssertionError(f"node failed: {done.stderr}")
    return json.loads(done.stdout)


@unittest.skipUnless(shutil.which("node"), "node is not installed on this box")
class EditorKeysTests(unittest.TestCase):
    """editorKeys against the two real schemas."""

    def test_a_legacy_voyager2_file_shows_no_field(self):
        schema = ps.load_schema("voyager2")
        legacy = {"processing": {"model_processing": {"ortho_tile_size": 256}}}
        out = editor_keys(schema, legacy)
        self.assertEqual(out["paths"], [])
        self.assertEqual(out["missing"], len(schema["keys"]))

    def test_a_file_with_some_keys_shows_exactly_those(self):
        schema = ps.load_schema("voyager2")
        values = {"voyager2": {"psx": {"save": False}, "preview": {"max_side_px": 1024}}}
        out = editor_keys(schema, values)
        self.assertEqual(sorted(out["paths"]), ["voyager2.preview.max_side_px", "voyager2.psx.save"])
        self.assertEqual(out["missing"], len(schema["keys"]) - 2)

    def test_a_false_or_zero_value_still_counts_as_held(self):
        schema = {"keys": [{"path": "a.flag", "type": "boolean"}, {"path": "a.n", "type": "integer"},
                           {"path": "a.s", "type": "string"}]}
        out = editor_keys(schema, {"a": {"flag": False, "n": 0, "s": ""}})
        self.assertEqual(out, {"paths": ["a.flag", "a.n", "a.s"], "missing": 0})

    def test_a_full_voyager1_file_shows_every_key(self):
        schema = ps.load_schema("voyager1")
        values: dict = {}
        for entry in schema["keys"]:
            node = values
            parts = entry["path"].split(".")
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = entry["default"]
        out = editor_keys(schema, values)
        self.assertEqual(out["missing"], 0)
        self.assertEqual(len(out["paths"]), len(schema["keys"]))

    def test_no_schema_or_no_values_is_empty(self):
        self.assertEqual(editor_keys(None, {}), {"paths": [], "missing": 0})
        self.assertEqual(editor_keys({"keys": [{"path": "x"}]}, None), {"paths": [], "missing": 1})


# Loads the real script the same way, then prints textRows for each value given.
ROWS_HARNESS = HARNESS.split("const out =")[0] + r"""
process.stdout.write(JSON.stringify(input.values.map((v) => context.window.VoyagerTools.textRows(v))));
"""


LINE_HARNESS = HARNESS.split("const out =")[0] + r"""
const tools = context.window.VoyagerTools;
process.stdout.write(JSON.stringify(input.values.map((v) => {
  const kept = typeof v === "string" ? v.replace(tools.trailingBreaks, "") : v;
  return [kept, tools.lineProblem("voyager2.flyover.blender", kept)];
})));
"""


def line_problems(values: list) -> list:
    """For each value, [what readEditor keeps after dropping trailing line breaks, lineProblem's sentence]."""
    payload = json.dumps({"js": str(JS_PATH), "values": values})
    done = subprocess.run([shutil.which("node"), "-e", LINE_HARNESS], input=payload, capture_output=True,
                          text=True, timeout=NODE_TIMEOUT_S)
    if done.returncode != 0:
        raise AssertionError(f"node failed: {done.stderr}")
    return json.loads(done.stdout)


def text_rows(values: list) -> list:
    """What textRows returns for each of `values`, run in node."""
    payload = json.dumps({"js": str(JS_PATH), "values": values})
    done = subprocess.run([shutil.which("node"), "-e", ROWS_HARNESS], input=payload, capture_output=True,
                          text=True, timeout=NODE_TIMEOUT_S)
    if done.returncode != 0:
        raise AssertionError(f"node failed: {done.stderr}")
    return json.loads(done.stdout)


@unittest.skipUnless(shutil.which("node"), "node is not installed on this box")
class TextRowsTests(unittest.TestCase):
    """textRows: a text value of more than 40 characters gets a full-width box
    that starts at one row per 50 characters, at most 20, and then grows to
    its content's height; shorter text keeps the one-line field."""

    def test_short_text_keeps_the_one_line_field(self):
        self.assertEqual(text_rows(["", "model", "x" * 40, None]), [0, 0, 0, 0])

    def test_a_program_path_starts_at_one_or_two_full_width_rows(self):
        path = "/opt/conda/envs/vicarius-vanguard/bin/python-with-a-longer-name"
        self.assertEqual(text_rows(["x" * 41, "x" * 50, path]), [1, 1, 2])

    def test_the_sketchfab_description_starts_at_one_row_per_50_characters(self):
        self.assertEqual(text_rows(["x" * 50, "x" * 51, "x" * 464]), [1, 2, 10])

    def test_very_long_text_starts_at_twenty_rows(self):
        self.assertEqual(text_rows(["x" * 100_000]), [20])

    def test_every_text_box_grows_to_its_content(self):
        js = JS_PATH.read_text(encoding="utf-8")
        render = js[js.index("function renderEditor("):js.index("function readEditor(")]
        self.assertIn('qa(pmEditor, "textarea[data-vt-type]").forEach(fitTextBox);', render)
        self.assertIn('box.style.height = "0px";', render)
        self.assertIn("content + TEXT_BOX_BORDER_PX", render)
        self.assertIn('["input", "focusin"]', render)
        self.assertIn('window.addEventListener("resize", function () { qa(pmEditor, "textarea[data-vt-type]").forEach(fitTextBox); });', render)

    def test_a_number_counts_by_its_digits(self):
        self.assertEqual(text_rows([12345]), [0])

    def test_the_asset_version_moved_with_the_text_box(self):
        self.assertGreaterEqual(self._stamp(), "20261225a")

    def test_the_asset_version_moved_with_the_one_line_check(self):
        self.assertGreaterEqual(self._stamp(), "20261225b")

    def _stamp(self) -> str:
        views_text = (CLONE / "voyagertools" / "views.py").read_text(encoding="utf-8")
        stamp = re.search(r'^ASSET_VERSION = "(\d{8}[a-z])"$', views_text, re.MULTILINE)
        self.assertIsNotNone(stamp)
        return stamp.group(1)


@unittest.skipUnless(shutil.which("node"), "node is not installed on this box")
class OneLineTests(unittest.TestCase):
    """readEditor keeps a text value to one line: a trailing line break from a
    paste is dropped, any other line break or control character is refused
    with a sentence naming the setting, and ordinary text passes untouched."""

    def test_a_trailing_line_break_from_a_paste_is_dropped(self):
        self.assertEqual(line_problems(["/snap/bin/blender\n", "/snap/bin/blender\r\n"]),
                         [["/snap/bin/blender", ""], ["/snap/bin/blender", ""]])

    def test_an_inner_break_or_control_character_is_refused(self):
        for value in ["a\nb", "a\rb", "a\tb", "a\u0000b", "a\u001bb", "a\u2028b", "a\u0085b"]:
            with self.subTest(repr(value)):
                kept, problem = line_problems([value])[0]
                self.assertEqual(kept, value)
                self.assertTrue(problem.startswith("voyager2.flyover.blender: one line only"), problem)

    def test_awkward_but_plain_text_passes(self):
        values = ['a "quote"', "key: value", "- dash", "!!python/object", "x" * 10_000, ""]
        self.assertEqual(line_problems(values), [[v, ""] for v in values])

    def test_read_editor_applies_the_check_to_text_and_skips_a_read_only_key(self):
        js = JS_PATH.read_text(encoding="utf-8")
        read = js[js.index("function readEditor("):js.index("function renderDiff(")]
        self.assertIn("if (input.disabled) return;", read)
        self.assertIn("lineProblem(path, value)", read)
        self.assertIn("input.value.replace(TRAILING_BREAKS_RE", read)


class ReadOnlyKeyTests(unittest.TestCase):
    """Publish to Sketchfab shows the file's value in a tick box that cannot be
    changed, with no pointer, because Voyager 2 ignores the key."""

    def test_the_schema_marks_sketchfab_enabled_read_only(self):
        keys = {entry["path"]: entry for entry in ps.load_schema("voyager2")["keys"]}
        self.assertIs(keys["voyager2.sketchfab.enabled"].get("readonly"), True)
        self.assertEqual([path for path, entry in keys.items() if entry.get("readonly")],
                         ["voyager2.sketchfab.enabled"])

    def test_a_read_only_tick_box_is_disabled_and_shows_no_pointer(self):
        js = JS_PATH.read_text(encoding="utf-8")
        self.assertIn('var fixed = key.readonly ? " disabled" : "";', js)
        css = (CLONE / "static" / "voyager_tools.css").read_text(encoding="utf-8")
        self.assertIn(".voyager-tools .vt-editor .opt.is-readonly { cursor: default;", css)


if __name__ == "__main__":
    unittest.main()
