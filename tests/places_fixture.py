#!/usr/bin/env python3
"""
Module: tests/places_fixture.py
Purpose: One made-up build on the new places for the cleaner, rewind and
         gate tests: the 3D places settings from the shared test fixture
         (fixture_places.load_fixture, the made-up places of
         /mnt/rip/vicarius_drive/vicarius/_METADATA/3d/tests/fixtures/places3d_format2.json),
         a Voyager 1 batch record on the new places with one done turn whose
         own deposit check passed, its folder on disk inside a temporary folder, and the copies index line
         that turn wrote for its working copy. Every place name comes from the fixture; no
         test names a share or reaches a real drive.
Inputs:  a temporary folder.
Outputs: a NewBuild with the settings, the record, the folder and the line.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

VICARIUS_ROOT = Path(os.environ.get("VICARIUS_ROOT") or "/mnt/rip/vicarius_drive/vicarius")
LIBRARY_TESTS = VICARIUS_ROOT / "_METADATA" / "3d" / "tests"
sys.path.insert(0, str(LIBRARY_TESTS))
sys.path.insert(0, str(LIBRARY_TESTS.parent))

import fixture_places  # noqa: E402
import layout3d  # noqa: E402

ENV_KEYS = (layout3d.SETTINGS_ENV, layout3d.STATE_DIR_ENV)
BATCH_ID = "batch_20261225-080012"
STARTED = datetime(2026, 12, 25, 8, 0)
TRANSECT = "SCP_T2"
SITE, NUMBER = "SCP", "T2"
IDS = ("SCP_T2_2023ann", "SCP_T2_2024_pbl")
TOKENS = ("2023ann", "2024_pbl")
WORKING_INDEX = 1   # the fixture's working place whose share is named for its tree
SEASON_SET = "2023ann+2024_pbl"   # layout3d.season_set_name(IDS), as the driver records it
COPY_ID = "C20261225-093000-1"    # the copy id the deposit of turn 1 recorded


class NewBuild:
    """A made-up Voyager 1 build on the new places, laid out under `tmp`.

    Attributes: settings, place (the working place), batch (the record),
    turn, folder (the local processing folder, made on disk), working (the
    working copy's server folder), line (its copies index line), copies.
    """

    def __init__(self, tmp: str, make_folder: bool = True):
        self.saved_env = {key: os.environ.get(key) for key in ENV_KEYS}
        self.settings = fixture_places.load_fixture(tmp)
        self.layout = layout3d
        self.place = fixture_places.fx_place(self.settings, "working", WORKING_INDEX)
        self.batch_folder = layout3d.batch_folder_name(STARTED, [(SITE, NUMBER)], TOKENS, "LO")
        stage = layout3d.local_stage_folder(self.settings, "voyager1", self.batch_folder, TRANSECT).path
        self.folder = os.path.join(stage, TRANSECT + "_3D")
        project = layout3d.working_project_folder(self.place, TRANSECT)
        self.working = project.path
        self.turn = {"id": 1, "type": "tcrmp3d", "phase": 1, "status": "done", "transect_folder": TRANSECT,
                     "X": stage, "select": {"ids": list(IDS)}, "deposit_place": self.place.name,
                     "shelf": {TRANSECT + "_3D": self.working}, "season_set": SEASON_SET,
                     "copy_ids": [COPY_ID],
                     "verify": {"deposit": {"passed": True, "per_folder": {TRANSECT + "_3D": {"passed": True}}}},
                     "deposit_set": [{"transect": TRANSECT, "processing_location": self.folder,
                                      "readable_ids": list(IDS)}]}
        self.batch = {"batch_id": BATCH_ID, "lane": "voyager1", "layout_version": 2, "initials": "LO",
                      "batch_folder": self.batch_folder, "status": "done", "turns": [self.turn]}
        self.line = {"copy_id": COPY_ID, "what": "working", "status": "current", "site": SITE, "transect": NUMBER,
                     "place": self.place.name, "relative_path": project.relative, "check_state": "matched",
                     "season_set": SEASON_SET, "note": f"deposited by batch {BATCH_ID} turn 1"}
        self.copies = [self.line]
        self.top = layout3d.local_stage_folder(self.settings, "voyager1").path.rsplit("/", 1)[0]
        if make_folder:
            os.makedirs(os.path.join(self.folder, "frames"), exist_ok=True)
            Path(self.folder, "frames", "f1.tiff").write_bytes(b"x" * 10)

    def restore_env(self) -> None:
        """Put the two settings variables back as they were before the fixture set them."""
        for key, value in self.saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
