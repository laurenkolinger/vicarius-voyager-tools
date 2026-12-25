#!/usr/bin/env python3
"""
Module: tests/test_clean_new_places_js.py
Purpose: Drives the Clean old stage folders pane of static/voyager_tools.js in
         headless Chrome against a stubbed fetch, for a build on the new
         places: the scan lists it under the Voyager 1 stage of the new places
         with its working copy, the confirmation names the folder to be
         removed and the working copy it was compared with, and the result
         names the folder removed and that working copy. A problem sentence of
         the new places shows under its list. A folder on the old places keeps
         its Shelf words.
Inputs:  the real panel (test_settings_panes.PanesCase renders it through a
         Flask test client); headless Chrome at /usr/bin/google-chrome.
Outputs: unittest results; every harness file sits in a temporary folder removed in tearDown.

Run from the clone root:
    /usr/bin/python3 -m unittest tests.test_clean_new_places_js -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_settings_panes import PanesCase  # noqa: E402

STAGE = "/mnt/made-up/processing/TCRMP_3D_voyager1"
NEW_FOLDER = STAGE + "/20261225-0800_SCP-T2_2023ann-2024pbl_LO/SCP_T2/SCP_T2_3D"
WORKING = "/volume95/MADE_UP_WORKING/TCRMP_3D_working/SCP/SCP_T2"
OLD_FOLDER = "/mnt/rip/driver_staging/batch_20260901-000000/turn001/BPT_T1_3D"
SHELF = "/volume90/OLD_SHELF_TEST/driver_deposits/run1/BPT_T1_3D"


def plan(path, copy, **extra):
    """One folder line of the scan as the panel answers it."""
    out = {"path": path, "name": path.rsplit("/", 1)[1], "readable_ids": ["SCP_T2_2023ann"], "shelf_path": copy,
           "status": "identical", "mismatches": [], "files": 3, "bytes": 3 * 1024 ** 3, "deletable": True,
           "detail": "matches"}
    out.update(extra)
    return out


WORKBENCH = {
    "roots": ["/mnt/rip/driver_staging"], "problems": [], "excluded": [], "voyager2_stage": None,
    "folders": [plan(OLD_FOLDER, SHELF, readable_ids=["BPT_T1_2023ann"])],
    "new_places": {"stage": STAGE, "problems": ["The working copy lines of the copies index could not be read (x); "
                                                "VICARIUS removes nothing of a build on the new places until they can."],
                   "folders": [plan(NEW_FOLDER, WORKING, working_copy=WORKING, layout_version=2,
                                    batch_id="batch_20261225-080012", turn_id=1)]},
}
DELETED = {"ok": True, "deleted": NEW_FOLDER, "bytes": 3 * 1024 ** 3, "working_copy": WORKING, "problems": []}


class CleanNewPlaces(PanesCase):
    def routes(self) -> dict:
        routes = self.base_routes()
        routes["GET /voyager-tools/api/workbench"] = [{"body": WORKBENCH}]
        routes["POST /voyager-tools/api/workbench/delete"] = [{"body": DELETED}]
        return routes

    def test_new_build_names_its_working_copy_in_the_confirmation_and_result(self):
        steps = r"""
        showPane('workbench');
        vt('wb-scan').click();
        check(results, 'scanned', await waitFor(function () { return !!vt('wb-new-body').querySelector('[data-vt-delete]'); }));
        check(results, 'stage_line', /Voyager 1 stage on the new places: \/mnt\/made-up\/processing\/TCRMP_3D_voyager1/.test(vt('wb-new-root').textContent), vt('wb-new-root').textContent);
        var row = vt('wb-new-body').textContent;
        check(results, 'row_working', row.indexOf('Working copy: /volume95/MADE_UP_WORKING/TCRMP_3D_working/SCP/SCP_T2') >= 0, row);
        check(results, 'row_no_shelf', row.indexOf('Shelf:') < 0, row);
        check(results, 'problem', /copies index could not be read/.test(vt('wb-new-problems').textContent), vt('wb-new-problems').textContent);
        var old = vt('wb-body').textContent;
        check(results, 'old_shelf', old.indexOf('Shelf: /volume90/OLD_SHELF_TEST/driver_deposits/run1/BPT_T1_3D') >= 0, old);
        var button = vt('wb-new-body').querySelector('[data-vt-delete]');
        check(results, 'tip', /working copy/.test(button.title) && !/Shelf/.test(button.title), button.title);
        button.click();
        await waitFor(function () { return !!dialog(); });
        var text = dialog().textContent;
        check(results, 'dialog_folder', text.indexOf('Delete ' + '/mnt/made-up/processing/TCRMP_3D_voyager1/20261225-0800_SCP-T2_2023ann-2024pbl_LO/SCP_T2/SCP_T2_3D') >= 0, text);
        check(results, 'dialog_working', text.indexOf('working copy at /volume95/MADE_UP_WORKING/TCRMP_3D_working/SCP/SCP_T2') >= 0, text);
        check(results, 'dialog_no_shelf', text.indexOf('Shelf') < 0, text);
        dialog().querySelector('[data-vt-dialog="ok"]').click();
        check(results, 'deleted', await waitFor(function () { return /Deleted/.test(vt('wb-result').textContent); }));
        var result = vt('wb-result').textContent;
        check(results, 'result_folder', result.indexOf('SCP_T2/SCP_T2_3D') >= 0, result);
        check(results, 'result_working', result.indexOf('matched the working copy at /volume95/MADE_UP_WORKING/TCRMP_3D_working/SCP/SCP_T2') >= 0, result);
        """
        self.run_steps("clean_new_places", steps, routes=self.routes())

    def test_old_build_confirmation_keeps_its_shelf_words(self):
        steps = r"""
        showPane('workbench');
        vt('wb-scan').click();
        check(results, 'scanned', await waitFor(function () { return !!vt('wb-body').querySelector('[data-vt-delete]'); }));
        vt('wb-body').querySelector('[data-vt-delete]').click();
        await waitFor(function () { return !!dialog(); });
        var text = dialog().textContent;
        check(results, 'dialog_shelf', text.indexOf('The Shelf copy at /volume90/OLD_SHELF_TEST/driver_deposits/run1/BPT_T1_3D matched it file for file by name and size') >= 0, text);
        check(results, 'dialog_no_working', text.indexOf('working copy') < 0, text);
        """
        self.run_steps("clean_old_places", steps, routes=self.routes())


if __name__ == "__main__":
    unittest.main()
