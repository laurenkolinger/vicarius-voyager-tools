#!/usr/bin/env python3
"""
Module: tests/test_requirements.py
Purpose: Keeps requirements.txt equal to the third-party packages the panel
         really imports, each pinned to one version, so an install from
         GitHub can import the blueprint, the smoke-test host and the tests.
         Every import of voyagertools/, standalone_app.py, scripts/ and
         tests/ is read with ast (imports inside functions included) and
         sorted into the standard library, this clone's own modules, the
         VICARIUS sibling libraries loaded from the platform tree, and
         third-party packages, which must each have one pinned line.
Inputs:  the clone's Python files and requirements.txt.
Outputs: unittest results; no file is written.

Run from the clone root:
    /usr/bin/python3 -m unittest tests.test_requirements -v
"""
from __future__ import annotations

import ast
import re
import sys
import unittest
from pathlib import Path

CLONE = Path(__file__).resolve().parent.parent
REQUIREMENTS = CLONE / "requirements.txt"
SOURCE_GLOBS = ("voyagertools/*.py", "standalone_app.py", "scripts/*.py", "tests/*.py")
# Libraries of the VICARIUS platform tree (the TCRMP 3D registry tools and the
# manual edit clone), put on sys.path at run time, and Metashape's own module,
# which exists only inside `metashape -r` (scripts/rewind_chunk.py); fixture_places is the 3D
# library's own test fixture (vicarius/_METADATA/3d/tests/fixture_places.py), read by tests/places_fixture.py.
PLATFORM_LIBRARIES = {"registry", "layout3d", "naming3d", "scale_backfill", "manualedit", "Metashape",
                      "fixture_places"}
# The import name of each third-party package and the name pip installs it by.
DISTRIBUTIONS = {"yaml": "PyYAML", "flask": "Flask"}
PIN = re.compile(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)==(?P<version>\d+(\.\d+)*)$")


def local_names() -> set[str]:
    """Top-level names this clone provides itself: its package, its host, its scripts and its test modules."""
    names = {"voyagertools", "standalone_app", "tests"}
    for folder in ("tests", "scripts"):
        names.update(path.stem for path in (CLONE / folder).glob("*.py"))
    return names


def imported_names(source: str) -> set[str]:
    """The top-level module names one Python source imports, at any depth."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def third_party_imports() -> dict[str, set[str]]:
    """Each third-party import name and the files that import it."""
    found: dict[str, set[str]] = {}
    skip = set(sys.stdlib_module_names) | local_names() | PLATFORM_LIBRARIES | {"__future__"}
    for pattern in SOURCE_GLOBS:
        for path in sorted(CLONE.glob(pattern)):
            for name in imported_names(path.read_text(encoding="utf-8")) - skip:
                found.setdefault(name, set()).add(str(path.relative_to(CLONE)))
    return found


def read_requirements(text: str) -> dict[str, str]:
    """The pinned lines of a requirements file as {lower-case name: version}.

    Raises:
        ValueError: for a line that is not `Name==X.Y.Z`, or a name listed twice.
    """
    pins: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        match = PIN.match(line)
        if not match:
            raise ValueError(f"requirements.txt line {number}: {raw!r} is not pinned as Name==X.Y.Z")
        name = match.group("name").lower()
        if name in pins:
            raise ValueError(f"requirements.txt line {number}: {match.group('name')} is listed twice")
        pins[name] = match.group("version")
    return pins


class RequirementsTests(unittest.TestCase):
    """requirements.txt against the clone's own imports."""

    def test_every_third_party_import_has_a_known_package(self):
        unknown = {name: sorted(files) for name, files in third_party_imports().items()
                   if name not in DISTRIBUTIONS}
        self.assertEqual(unknown, {}, "add these imports to DISTRIBUTIONS and to requirements.txt")

    def test_every_imported_package_is_pinned(self):
        pins = read_requirements(REQUIREMENTS.read_text(encoding="utf-8"))
        for name in third_party_imports():
            self.assertIn(DISTRIBUTIONS.get(name, name).lower(), pins, name)

    def test_nothing_is_listed_that_the_clone_does_not_import(self):
        pins = read_requirements(REQUIREMENTS.read_text(encoding="utf-8"))
        wanted = {DISTRIBUTIONS[name].lower() for name in third_party_imports() if name in DISTRIBUTIONS}
        self.assertEqual(sorted(set(pins) - wanted), [])

    def test_flask_and_pyyaml_are_the_imports_today(self):
        self.assertEqual(sorted(third_party_imports()), ["flask", "yaml"])


class ReadRequirementsTests(unittest.TestCase):
    """The small parser on hostile input."""

    def test_pins_comments_and_blank_lines(self):
        self.assertEqual(read_requirements("# head\n\nFlask==3.1.3  # web\nPyYAML==6.0.1\n"),
                         {"flask": "3.1.3", "pyyaml": "6.0.1"})

    def test_a_loose_or_malformed_line_is_refused(self):
        for bad in ("pyyaml>=6.0", "flask", "flask==", "flask==3.x", "-e .", "flask == 3.1.3", "https://x/y.whl"):
            with self.assertRaises(ValueError, msg=bad):
                read_requirements(bad)

    def test_a_name_listed_twice_is_refused(self):
        with self.assertRaises(ValueError):
            read_requirements("Flask==3.1.3\nflask==3.1.2\n")

    def test_an_empty_file_pins_nothing(self):
        self.assertEqual(read_requirements(""), {})


if __name__ == "__main__":
    unittest.main()
