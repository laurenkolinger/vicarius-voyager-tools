"""
Module: blackbox/tests/test_smoke.py
Purpose: Smoke level for the Atlas control panel: health on both routes, the
         page and one read route in admin mode, refusals outside admin mode
         and with a wrong PIN, the lock gate with health still up, and proof
         that the page, the read route and health call no stand-in (driver,
         git, deletion, Metashape, registry, storage server).
Inputs:  the fixtures of conftest.py and expected.json.
Outputs: pass or fail.
"""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.smoke
HEALTH = "/voyager-tools/api/health"
ALIAS = "/api/health"
PROMPTS = "/voyager-tools/api/prompts"


def test_health_has_the_contract_shape_on_both_routes(http, expected):
    bodies = []
    for path in (HEALTH, ALIAS):
        answer = http.get(path)
        assert answer.status_code == 200
        body = answer.json()
        assert sorted(body) == expected["health_keys"]
        assert body["status"] == expected["health_status"]
        assert body["module"] == expected["module"]
        assert body["locked"] is False
        assert isinstance(body["contract"], int)
        bodies.append(body)
    assert bodies[0] == bodies[1]


def test_page_and_one_read_route_answer_in_admin_mode(admin, expected):
    page = admin.get("/voyager-tools/")
    assert page.status_code == 200
    assert "Lauren Olinger" in page.text
    answer = admin.get(PROMPTS)
    assert answer.status_code == 200
    body = answer.json()
    assert body["exists"] is True
    assert expected["prompts_title"] in body["html"]
    assert body["html"].count("<li>") == expected["prompts_list_items"]


def test_outside_admin_mode_and_with_a_wrong_pin_are_refused(http, expected):
    refused = http.get(PROMPTS)
    assert refused.status_code == 401
    assert refused.json() == expected["unauthorised_body"]
    wrong = http.post("/api/admin/unlock", json={"pin": "not-the-pin"})
    assert wrong.status_code == 401
    assert wrong.json()["error"] == expected["wrong_pin_error"]
    assert http.get(PROMPTS).status_code == 401


def test_lock_gate_answers_423_while_health_stays_up(admin, expected, lock_on):
    page = admin.get("/voyager-tools/")
    assert page.status_code == expected["lock_status"]
    assert expected["lock_message"].split(". Email")[0] in page.text
    assert "mailto:" in page.text
    api = admin.get(PROMPTS)
    assert api.status_code == expected["lock_status"]
    assert api.json()["error"] == "locked"
    health = admin.get(HEALTH)
    assert health.status_code == 200
    assert health.json()["locked"] is True


def test_no_stand_in_was_called(admin, stand_in_calls):
    before = stand_in_calls()
    assert admin.get("/voyager-tools/").status_code == 200
    assert admin.get(PROMPTS).status_code == 200
    assert admin.get(HEALTH).status_code == 200
    assert stand_in_calls() == before
