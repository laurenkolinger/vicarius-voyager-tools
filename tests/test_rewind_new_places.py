#!/usr/bin/env python3
"""
Module: tests/test_rewind_new_places.py
Purpose: The two rewinds on the new places. Voyager 1: a psx_file cell in
         server form (written by the deposit of a build on the new places)
         is read as the project of the same name inside the local folder,
         or no chunk is removed, never a joined nonsense path; a processing
         location in a store of the new places is refused with its own
         sentence. Voyager 2: an output folder in a store of the new places
         is refused with its own sentence. The old places read as before.
Inputs:  made-up places in a temporary folder (tests/places_fixture.py), a fake registry.
Outputs: unittest results; every temporary folder is removed in tearDown.

Run from the clone root:
    /usr/bin/python3 -m unittest tests.test_rewind_new_places -v
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from voyagertools import clean_workbench as cw  # noqa: E402
from voyagertools import rewind  # noqa: E402
from voyagertools import rewind_voyager2 as rv2  # noqa: E402
import places_fixture as pf  # noqa: E402

HOST = "storage-host"
# A made-up Shelf folder outside every store tree of the fixture, standing for the old places.
OLD_SHELF = "/volume90/OLD_SHELF_TEST/driver_deposits"
REGISTRY = SimpleNamespace(MANUAL_EDIT_STATUS_COLUMN="manual_edit_status", ME_DONE="done", ME_BLANK="",
                           MANUAL_EDIT_IN_FLIGHT=("editing", "review", "upload"),
                           manual_edit_reset_allowed=lambda *_a: True)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vt-rw-")
        self.b = pf.NewBuild(self.tmp)
        self.test = cw.store_path_test(self.b.layout, self.b.settings)

    def tearDown(self):
        self.b.restore_env()
        shutil.rmtree(self.tmp, ignore_errors=True)


class Voyager1(Base):
    def row(self, **cells):
        return dict({"readable_id": "SCP_T2_2023ann", "processing_location": self.b.folder}, **cells)

    def test_server_form_psx_file_read(self):
        local_psx = os.path.join(self.b.folder, "SCP_T2_2023_2024.psx")
        Path(local_psx).write_text("x", encoding="utf-8")
        row = self.row(psx_file=f"{HOST}:{self.b.working}/SCP_T2_2023_2024.psx")
        plan = rewind.plan(row, rewind.TARGET_BEFORE_STEP1, "20261225-100000", registry_mod=REGISTRY)
        self.assertEqual(plan["chunk"], {"psx": local_psx, "present": True})

    def test_server_form_psx_of_another_folder_removes_no_chunk(self):
        row = self.row(psx_file=f"{HOST}:{self.b.place.root}/MRS_T1/MRS_T1_3D/MRS_T1_2023_2024.psx")
        plan = rewind.plan(row, rewind.TARGET_BEFORE_STEP1, "20261225-100000", registry_mod=REGISTRY)
        self.assertIsNone(plan["chunk"])
        self.assertTrue(any("names a copy on the server" in w for w in plan["warnings"]))

    def test_server_form_psx_with_dot_dot_removes_no_chunk(self):
        row = self.row(psx_file=f"{HOST}:{self.b.working}/../../x/SCP_T2_3D/../../etc.psx")
        plan = rewind.plan(row, rewind.TARGET_BEFORE_STEP1, "20261225-100000", registry_mod=REGISTRY)
        self.assertIsNone(plan["chunk"])

    def test_local_psx_reads_as_before(self):
        row = self.row(psx_file="SCP_T2_2023_2024.psx")
        plan = rewind.plan(row, rewind.TARGET_BEFORE_STEP1, "20261225-100000", registry_mod=REGISTRY)
        self.assertEqual(plan["chunk"]["psx"], os.path.join(self.b.folder, "SCP_T2_2023_2024.psx"))

    def test_working_copy_location_refused_with_its_own_sentence(self):
        row = self.row(processing_location=f"{HOST}:{self.b.working}")
        why = rewind.refusal(row, rewind.TARGET_BEFORE_STEP1, lambda _r: False, registry_mod=REGISTRY,
                             is_new_store=self.test)
        self.assertIn("working store of the new places", why)
        self.assertNotIn("pull-back", why)
        old = rewind.refusal(row, rewind.TARGET_BEFORE_STEP1, lambda _r: False, registry_mod=REGISTRY)
        self.assertIn("pull-back", old)


class Voyager2(Base):
    def test_output_on_the_products_store_refused_with_its_own_sentence(self):
        product = self.b.layout.product_folder(pf.fixture_places.fx_place(self.b.settings, "products", 0),
                                               "SCP", "T2", "SCP_T2_2023ann").path
        recorded = [("SCP_T2_2023ann", f"{HOST}:{product}")]
        with self.assertRaises(rv2.Voyager2Refused) as caught:
            rv2._shelf_folder(recorded, "SCP_T2", HOST, OLD_SHELF,
                              is_new_store=self.test)
        self.assertIn("products store of the new places", str(caught.exception))
        self.assertIn(product, str(caught.exception))

    def test_shelf_output_reads_as_before(self):
        shelf = OLD_SHELF
        recorded = [("SCP_T2_2023ann", f"{HOST}:{shelf}/run1/SCP_T2_3doutput")]
        self.assertEqual(rv2._shelf_folder(recorded, "SCP_T2", HOST, shelf, is_new_store=self.test),
                         rv2._shelf_folder(recorded, "SCP_T2", HOST, shelf))


if __name__ == "__main__":
    unittest.main()
