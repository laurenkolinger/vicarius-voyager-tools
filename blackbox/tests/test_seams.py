"""
Module: blackbox/tests/test_seams.py
Purpose: Integration level for the Atlas control panel kit: every seam of
         the panel is a stand-in or on the short list left as built, each
         refusing stand-in records its call and refuses, the probe never
         calls anything that is not a stand-in, and the action routes
         (rewind, spot redo, Workbench scan and delete, processing order)
         stop at the first stand-in with one JSON sentence, so no test can
         reach the registry, the storage server or a Workbench folder.
Inputs:  the fixtures of conftest.py and expected.json.
Outputs: pass or fail.
"""
from __future__ import annotations

import httpx
import pytest

pytestmark = pytest.mark.integration
SEAMS = "/_testhost/seams"
PROBE = "/_testhost/probe/"
REGISTRY = "registry"
ROW = "MRS_T1_2024ann"
# Each action route with a body its own checks accept, so the first thing
# that can stop it is the registry stand-in.
ACTION_ROUTES = (
    ("GET", "/voyager-tools/api/state", None),
    ("GET", "/voyager-tools/api/order", None),
    ("POST", "/voyager-tools/api/order", {"transects": ["MRS_T1"], "initials": "LO"}),
    ("GET", "/voyager-tools/api/workbench", None),
    ("POST", "/voyager-tools/api/workbench/delete",
     {"path": "/kit/workbench/MRS_T1_3D", "initials": "LO", "confirm": True}),
    ("POST", "/voyager-tools/api/rewind/plan", {"readable_id": ROW, "target": "before_step2"}),
    ("POST", "/voyager-tools/api/rewind/apply",
     {"readable_id": ROW, "target": "before_step1", "initials": "LO", "confirm": True}),
    ("POST", "/voyager-tools/api/rewind/apply",
     {"readable_id": ROW, "target": "before_step2", "initials": "LO", "confirm": True}),
    ("POST", "/voyager-tools/api/spot-redo",
     {"readable_id": ROW, "phase": "voyager1", "initials": "LO", "confirm": True}),
)


def test_every_seam_is_a_stand_in_or_on_the_short_local_list(base_url, expected):
    answer = httpx.get(base_url + SEAMS, timeout=10)
    assert answer.status_code == 200
    body = answer.json()
    assert body["stand_ins"] == expected["stand_in_seams"]
    assert body["local"] == expected["local_seams"]
    assert body["rewind_move"] == {"apply": True, "spot_redo": True}


def test_each_refusing_stand_in_records_the_call_and_refuses(base_url, expected, stand_in_calls):
    for seam in expected["refusing_seams"]:
        before = stand_in_calls()
        answer = httpx.post(base_url + PROBE + seam, timeout=10)
        assert answer.status_code == 200, seam
        body = answer.json()
        assert body["refused"] is True, seam
        assert body["status"] == expected["kit_refusal_status"], seam
        assert body["error"] == expected["kit_refusal"].format(seam=seam)
        assert body["recorded"] == [seam]
        assert stand_in_calls() == before + [seam]


def test_the_nas_config_stand_in_answers_an_empty_file(base_url, stand_in_calls):
    before = stand_in_calls()
    body = httpx.post(base_url + PROBE + "nas_config", timeout=10).json()
    assert body["refused"] is False and body["recorded"] == ["nas_config"]
    assert stand_in_calls() == before + ["nas_config"]


def test_the_probe_never_calls_a_seam_that_is_not_a_stand_in(base_url, expected, stand_in_calls):
    before = stand_in_calls()
    for seam in expected["local_seams"] + ["no_such_seam", "__init__"]:
        answer = httpx.post(base_url + PROBE + seam, timeout=10)
        assert answer.status_code == 409, seam
        assert answer.json()["error"] == "not a stand-in; not called"
    assert stand_in_calls() == before


def test_action_routes_stop_at_the_registry_stand_in(admin, expected, stand_in_calls):
    refusal = {"error": expected["kit_refusal"].format(seam=REGISTRY)}
    for method, path, body in ACTION_ROUTES:
        before = stand_in_calls()
        answer = admin.request(method, path, json=body)
        assert answer.status_code == expected["kit_refusal_status"], (method, path, answer.text[:200])
        assert answer.json() == refusal, (method, path)
        assert stand_in_calls() == before + [REGISTRY], (method, path)


def test_action_routes_are_still_refused_outside_admin_mode(http, expected, stand_in_calls):
    before = stand_in_calls()
    for method, path, body in ACTION_ROUTES:
        answer = http.request(method, path, json=body)
        assert answer.status_code == 401, (method, path)
        assert answer.json() == expected["unauthorised_body"]
    assert stand_in_calls() == before
