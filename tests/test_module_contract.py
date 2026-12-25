#!/usr/bin/env python3
"""
Module: tests/test_module_contract.py
Purpose: Pins the two module contract keys the panel declares empty on
         purpose: `parameters` (the panel takes no run parameters; its forms
         write settings files) and `cli` (the desktop imports the panel, so
         there is no command line). Every reader in the desktop takes an
         empty value the same as an absent one, so neither key may grow a
         script or an interactive flag by accident.
Inputs:  the clone's module.yaml.
Outputs: unittest results; no file is written.

Run from the clone root:
    /usr/bin/python3 -m unittest tests.test_module_contract -v
"""
from __future__ import annotations

import unittest
from pathlib import Path

import yaml

MODULE_YAML = Path(__file__).resolve().parent.parent / "module.yaml"


class ModuleContractTests(unittest.TestCase):
    """module.yaml's parameters and cli keys."""

    @classmethod
    def setUpClass(cls):
        cls.contract = yaml.safe_load(MODULE_YAML.read_text(encoding="utf-8"))

    def test_parameters_is_declared_and_empty(self):
        self.assertIn("parameters", self.contract)
        self.assertEqual(self.contract["parameters"], [])

    def test_cli_is_declared_and_names_no_command(self):
        self.assertIn("cli", self.contract)
        self.assertEqual(self.contract["cli"], {})

    def test_the_panel_stays_an_embedded_tool(self):
        self.assertEqual(self.contract["type"], "tool")
        self.assertEqual(self.contract["ui"]["style"], "voyager_tools")
        self.assertNotIn("launch", self.contract["ui"])


if __name__ == "__main__":
    unittest.main()
