#!/usr/bin/env python3
"""
Module: tests/test_voyager2_schema_sync.py
Purpose: Keeps the panel's Voyager 2 editor schema
         (voyagertools/params_schema_voyager2.yaml) equal to the parameters
         module 3D_phase2 reads, so the parameter defaults editor can show and
         check every one of them. The fixture tests/fixtures/voyager2_defaults.yaml
         is a values copy of 3D_phase2's config/voyager2_defaults.yaml, so the
         schema is checked on any machine; the live tests compare the fixture
         with the module's own file whenever the 3D_phase2 clone is present,
         and fail when Voyager 2 gains a key the panel lacks. Also pins the
         nonempty rule, the Voyager 2 ranges of the colour correction,
         flyover and Sketchfab keys, that the schema and the fixture carry no
         machine path or address, and that the editor still shows only the
         keys a loaded file holds, so a save of the current default writes no
         new key.
Inputs:  the schema beside voyagertools/paramsstore.py, the fixture, and
         (read only, when present) the 3D_phase2 clone's defaults file.
Outputs: unittest results; no file is written.

Run from the clone root:
    /usr/bin/python3 -m unittest tests.test_voyager2_schema_sync -v
"""
from __future__ import annotations

import copy
import os
import re
import shutil
import sys
import unittest
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from voyagertools import paramsstore as ps  # noqa: E402

FIXTURE = HERE / "fixtures" / "voyager2_defaults.yaml"
SCHEMA_PATH = HERE.parent / "voyagertools" / "params_schema_voyager2.yaml"
VICARIUS_ROOT = Path(os.environ.get("VICARIUS_ROOT", "/mnt/rip/vicarius_drive/vicarius"))
LIVE_DEFAULTS = VICARIUS_ROOT / "modules" / "3D_phase2" / "github_repo" / "config" / "voyager2_defaults.yaml"
HOME_PREFIX = "~/"

# The 18 keys Voyager 2 added after the schema was written: colour correction
# (2026-11-03), the flyover video (2026-11-05) and the Sketchfab copy.
ADDED_BLOCKS = {
    "colour_correction": ("enabled", "interpreter", "threads", "timeout_s"),
    "flyover": ("enabled", "interpreter", "blender", "timeout_s"),
    "sketchfab": ("enabled", "max_faces", "texture_size_px", "max_upload_mb", "is_private", "is_draft",
                  "keyring_entry", "reencode_interpreter", "tags", "description_template"),
}
ADDED_KEYS = tuple(f"voyager2.{block}.{key}" for block, keys in ADDED_BLOCKS.items() for key in keys)
# The blocks a file saved from the current default (voyagerparams voyager2 v1.1.0) lacks.
NOT_IN_CURRENT_DEFAULT = ("flyover", "sketchfab")
IPV4 = re.compile(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b")


def schema_keys() -> dict:
    """The schema's key entries by dotted path."""
    return {entry["path"]: entry for entry in ps.load_schema("voyager2")["keys"]}


def fixture_values() -> dict:
    """The fixture's values mapping (the whole file, `voyager2:` block included)."""
    return yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))


def same_default(schema_default, module_value) -> bool:
    """Whether a schema default stands for a module value. A schema string
    that starts with ~/ is a path under the home folder of the account that
    runs Voyager 2, so it matches itself (the fixture's form) or an absolute
    path that ends with the rest (the module's own file)."""
    if isinstance(schema_default, str) and schema_default.startswith(HOME_PREFIX) and module_value != schema_default:
        return (isinstance(module_value, str) and module_value.startswith("/")
                and module_value.endswith(schema_default[1:]))
    return schema_default == module_value and type(schema_default) is type(module_value)


def with_value(path: str, value) -> dict:
    """The fixture's values with one dotted path set to `value`."""
    values = copy.deepcopy(fixture_values())
    node = values
    parts = path.split(".")
    for part in parts[:-1]:
        node = node[part]
    node[parts[-1]] = value
    return values


class FixtureSyncTests(unittest.TestCase):
    """The schema against the fixture copy of Voyager 2's defaults."""

    def test_the_fixture_loads_with_every_added_key(self):
        flat = ps.flatten(fixture_values())
        for path in ADDED_KEYS:
            self.assertIn(path, flat)
        self.assertEqual(len(ADDED_KEYS), 18)

    def test_the_schema_holds_every_key_the_fixture_holds(self):
        missing = sorted(set(ps.flatten(fixture_values())) - set(schema_keys()))
        self.assertEqual(missing, [], "Voyager 2 reads keys the panel's schema lacks")

    def test_the_schema_holds_no_key_voyager2_refuses(self):
        extra = sorted(set(schema_keys()) - set(ps.flatten(fixture_values())))
        self.assertEqual(extra, [], "a version file carrying these keys is refused at launch")

    def test_every_schema_default_is_the_voyager2_default(self):
        keys = schema_keys()
        for path, value in ps.flatten(fixture_values()).items():
            if path in keys:
                self.assertTrue(same_default(keys[path]["default"], value),
                                "%s: schema %r, Voyager 2 %r" % (path, keys[path]["default"], value))

    def test_the_voyager2_defaults_pass_the_schema(self):
        self.assertEqual(ps.validate_values("voyager2", fixture_values()), [])

    def test_the_added_keys_sit_in_their_own_sections(self):
        keys = schema_keys()
        wanted = {"colour_correction": "colour", "flyover": "flyover", "sketchfab": "sketchfab"}
        for path in ADDED_KEYS:
            self.assertEqual(keys[path]["section"], wanted[path.split(".")[1]], path)


@unittest.skipUnless(LIVE_DEFAULTS.exists(), "the 3D_phase2 clone is not present")
class LiveSyncTests(unittest.TestCase):
    """The fixture and the schema against Voyager 2's own defaults file (read only)."""

    def setUp(self):
        self.live = ps.flatten(yaml.safe_load(LIVE_DEFAULTS.read_text(encoding="utf-8")))

    def test_the_schema_holds_every_key_voyager2_reads(self):
        missing = sorted(set(self.live) - set(schema_keys()))
        self.assertEqual(missing, [], "Voyager 2's defaults carry keys the panel's schema lacks")

    def test_the_fixture_is_a_current_copy(self):
        fixture = ps.flatten(fixture_values())
        self.assertEqual(sorted(fixture), sorted(self.live), "refresh tests/fixtures/voyager2_defaults.yaml")
        for path, value in self.live.items():
            self.assertTrue(same_default(fixture[path], value), "%s: fixture %r, Voyager 2 %r"
                            % (path, fixture[path], value))


class AddedKeyRuleTests(unittest.TestCase):
    """The panel refuses what Voyager 2's src/params.py refuses for the 18 keys."""

    def problems(self, path: str, value) -> list[str]:
        """Problems the panel finds after setting one key of the fixture."""
        return ps.validate_values("voyager2", with_value(path, value))

    def test_threads_run_from_1_to_16(self):
        for good in (1, 8, 16):
            self.assertEqual(self.problems("voyager2.colour_correction.threads", good), [], good)
        for bad in (0, 17, 2.5, True, "8"):
            self.assertTrue(self.problems("voyager2.colour_correction.threads", bad), bad)

    def test_time_limits_and_the_upload_limit_are_above_zero(self):
        for path in ("voyager2.colour_correction.timeout_s", "voyager2.flyover.timeout_s",
                     "voyager2.sketchfab.max_upload_mb"):
            self.assertTrue(self.problems(path, 0), path)
            self.assertTrue(self.problems(path, -5), path)
            self.assertEqual(self.problems(path, 0.5), [], path)

    def test_face_count_and_texture_size_ranges(self):
        cases = {"voyager2.sketchfab.max_faces": ((1000, 10_000_000), (999, 10_000_001, 1e6)),
                 "voyager2.sketchfab.texture_size_px": ((64, 16384), (63, 16385, 8192.0))}
        for path, (goods, bads) in cases.items():
            for good in goods:
                self.assertEqual(self.problems(path, good), [], (path, good))
            for bad in bads:
                self.assertTrue(self.problems(path, bad), (path, bad))

    def test_switches_are_true_or_false(self):
        for block, key in (("colour_correction", "enabled"), ("flyover", "enabled"), ("sketchfab", "enabled"),
                           ("sketchfab", "is_private"), ("sketchfab", "is_draft")):
            path = f"voyager2.{block}.{key}"
            self.assertTrue(self.problems(path, "yes"), path)
            self.assertTrue(self.problems(path, 1), path)

    def test_a_blank_program_path_or_entry_name_is_refused(self):
        for path in ("voyager2.colour_correction.interpreter", "voyager2.flyover.interpreter",
                     "voyager2.flyover.blender", "voyager2.sketchfab.reencode_interpreter",
                     "voyager2.sketchfab.keyring_entry"):
            for blank in ("", "   ", "\t"):
                problems = self.problems(path, blank)
                self.assertEqual(len(problems), 1, (path, blank))
                self.assertIn(path, problems[0])
            self.assertTrue(self.problems(path, 3), path)

    def test_tags_are_a_list_of_words(self):
        path = "voyager2.sketchfab.tags"
        self.assertEqual(self.problems(path, []), [])
        self.assertEqual(self.problems(path, ["TCRMP"]), [])
        for bad in (["TCRMP", ""], ["  "], ["TCRMP", 3], [None], "TCRMP"):
            self.assertTrue(self.problems(path, bad), bad)

    def test_the_description_is_any_text(self):
        self.assertEqual(self.problems("voyager2.sketchfab.description_template", "{site}"), [])
        self.assertTrue(self.problems("voyager2.sketchfab.description_template", 5))


class NonemptyRuleTests(unittest.TestCase):
    """check_value's nonempty rule on its own."""

    def test_a_string_needs_a_character_other_than_space(self):
        entry = {"path": "x", "type": "string", "default": "a", "nonempty": True}
        self.assertEqual(ps.check_value(entry, "a"), [])
        self.assertEqual(ps.check_value(entry, " a "), [])
        self.assertTrue(ps.check_value(entry, ""))
        self.assertTrue(ps.check_value(entry, " \n "))

    def test_a_list_needs_every_item_a_word(self):
        entry = {"path": "x", "type": "list", "default": [], "nonempty": True}
        self.assertEqual(ps.check_value(entry, []), [])
        self.assertEqual(ps.check_value(entry, ["a", "b c"]), [])
        self.assertTrue(ps.check_value(entry, ["a", ""]))
        self.assertTrue(ps.check_value(entry, [{"a": 1}]))

    def test_without_the_rule_blank_text_passes(self):
        entry = {"path": "x", "type": "string", "default": ""}
        self.assertEqual(ps.check_value(entry, ""), [])

    def test_the_rule_is_a_known_entry_field(self):
        self.assertIn("nonempty", ps.SCHEMA_ENTRY_FIELDS)


class PublicRepositoryTests(unittest.TestCase):
    """The schema and the fixture ship in a public repository."""

    def test_no_machine_path_or_address(self):
        for path in (SCHEMA_PATH, FIXTURE):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("/home/", text, path.name)
            self.assertNotIn("/mnt/", text, path.name)
            self.assertIsNone(IPV4.search(text), path.name)

    def test_no_key_holds_a_secret(self):
        for path in schema_keys():
            self.assertFalse(re.search(r"\.(token|secret|password|api_key)$", path), path)
        self.assertEqual(schema_keys()["voyager2.sketchfab.keyring_entry"]["default"], "sketchfab_token")


class PhaseTooltipTests(unittest.TestCase):
    """The phase choice's tooltip describes the two editor schemas as they are."""

    def test_voyager2_is_no_longer_called_a_draft(self):
        panel = (HERE.parent / "templates" / "voyager_tools" / "panel.html").read_text(encoding="utf-8")
        match = re.search(r'aria-label="About the phase choice" title="([^"]+)"', panel)
        self.assertIsNotNone(match)
        self.assertNotIn("draft", match.group(1))
        self.assertIn("schema", match.group(1))
        self.assertTrue(match.group(1).startswith("Choose "))

    def test_the_phase_tooltip_names_the_launch_refusal_and_closes_on_no_negation(self):
        panel = (HERE.parent / "templates" / "voyager_tools" / "panel.html").read_text(encoding="utf-8")
        text = re.search(r'aria-label="About the phase choice" title="([^"]+)"', panel).group(1)
        self.assertIn("Voyager 2 refuses at launch", text)
        closing = re.split(r"[.;,]\s", text.rstrip(". "))[-1]
        self.assertIsNone(NEGATION_RE.search(closing), closing)


NEGATION_RE = re.compile(r"\b(no|not|never|cannot|without|none|nothing)\b|n't\b", re.IGNORECASE)


class ReviewedWordingTests(unittest.TestCase):
    """The panel calls one site, transect and season a timepoint everywhere, as
    the 3D registry's glossary does, and the reviewed facts stay right."""

    def setUp(self):
        schema = ps.load_schema("voyager2")
        self.tooltips = {entry.get("path") or entry["id"]: entry["tooltip"]
                         for entry in schema["keys"] + schema["sections"]}

    def test_no_panel_text_says_survey(self):
        word = re.compile(r"\bsurveys?\b", re.IGNORECASE)
        for name in ("voyager1", "voyager2"):
            schema = ps.load_schema(name)
            for entry in schema["keys"] + schema["sections"]:
                for field in ("label", "tooltip"):
                    with self.subTest(name=name, entry=entry.get("path") or entry["id"], field=field):
                        self.assertIsNone(word.search(entry.get(field, "")))
        panel = (HERE.parent / "templates" / "voyager_tools" / "panel.html").read_text(encoding="utf-8")
        self.assertEqual(word.findall(" ".join(re.findall(r'title="([^"]*)"', panel))), [])

    def test_rasters_are_exported_on_their_own_extent(self):
        for section in ("dem", "orthomosaic"):
            self.assertNotIn("shared frame", self.tooltips[section])
            self.assertIn("own extent", self.tooltips[section])

    def test_the_upload_limit_counts_builds_and_leaves_a_note(self):
        text = self.tooltips["voyager2.sketchfab.max_upload_mb"]
        self.assertIn("60 percent of the previous face count, at most 3 builds in all", text)
        self.assertIn("leaves a note on the timepoint", text)
        self.assertNotIn("refuses", text)

    def test_the_read_only_switch_gives_no_instruction(self):
        text = self.tooltips["voyager2.sketchfab.enabled"]
        self.assertTrue(text.startswith("Voyager 2 ignores this value"), text)
        self.assertTrue(text.endswith("so the editor shows it read only."), text)

    def test_the_program_path_tooltips_ask_for_the_full_path(self):
        for path in ("voyager2.colour_correction.interpreter", "voyager2.flyover.interpreter",
                     "voyager2.sketchfab.reencode_interpreter", "voyager2.flyover.blender"):
            self.assertTrue(self.tooltips[path].startswith("Type the full path"), path)
        header = SCHEMA_PATH.read_text(encoding="utf-8").split("\nphase:")[0]
        self.assertIn("never expands ~", header)


try:
    from test_params_editor_js import editor_keys  # noqa: E402
except ImportError:  # pragma: no cover - the sibling test file always ships with this one
    editor_keys = None


@unittest.skipUnless(shutil.which("node") and editor_keys, "node is not installed on this box")
class EditorWritesNothingNewTests(unittest.TestCase):
    """The editor shows only the keys a loaded file holds, so a save from the
    current default (no flyover or Sketchfab block) adds neither block."""

    def test_a_file_without_the_flyover_and_sketchfab_blocks_shows_neither(self):
        values = fixture_values()
        for block in NOT_IN_CURRENT_DEFAULT:
            del values["voyager2"][block]
        out = editor_keys(ps.load_schema("voyager2"), values)
        shown = set(out["paths"])
        self.assertEqual(shown, set(ps.flatten(values)))
        self.assertFalse(any(p.split(".")[1] in NOT_IN_CURRENT_DEFAULT for p in shown))
        self.assertEqual(out["missing"], 14)
        for key in ADDED_BLOCKS["colour_correction"]:
            self.assertIn(f"voyager2.colour_correction.{key}", shown)

    def test_a_full_file_shows_every_key(self):
        out = editor_keys(ps.load_schema("voyager2"), fixture_values())
        self.assertEqual(out["missing"], 0)
        self.assertEqual(len(out["paths"]), len(ps.flatten(fixture_values())))


if __name__ == "__main__":
    unittest.main()
