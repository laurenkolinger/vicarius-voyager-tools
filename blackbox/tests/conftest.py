"""
Module: blackbox/tests/conftest.py
Purpose: Fixtures for the Atlas control panel kit: the hand derived expected
         values, a plain HTTP session with cookies, the throwaway PIN the
         host wrote, a lock switch that always leaves the module unlocked,
         and a reader of the host's list of stand-in calls.
Inputs:  the plugin fixtures base_url, run_dir and fixtures_dir.
Outputs: pytest fixtures.
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest


@pytest.fixture(scope="session")
def expected(fixtures_dir: Path) -> dict:
    """The hand derived expected values (blackbox/fixtures/expected.json)."""
    return json.loads((fixtures_dir / "expected.json").read_text())


@pytest.fixture()
def http(base_url):
    """A fresh HTTP session (own cookie jar) on the instance."""
    with httpx.Client(base_url=base_url, timeout=10) as session:
        yield session


@pytest.fixture()
def admin(http, run_dir):
    """The same session, in admin mode through the PIN the host made at start."""
    pin = (run_dir / "pin.txt").read_text()
    answer = http.post("/api/admin/unlock", json={"pin": pin})
    assert answer.status_code == 200
    return http


@pytest.fixture()
def lock_on(base_url):
    """Switch the module lock on; it is switched off again after the test."""
    def switch(on: bool):
        assert httpx.post(f"{base_url}/_testhost/lock", params={"on": "1" if on else "0"}, timeout=10).status_code == 200
    switch(True)
    yield
    switch(False)


@pytest.fixture()
def stand_in_calls(base_url):
    """A function that reads the seam name of every stand-in call the host has recorded so far, in order."""
    def read() -> list[str]:
        answer = httpx.get(f"{base_url}/_testhost/calls", timeout=10)
        assert answer.status_code == 200
        return [call["seam"] for call in answer.json()["calls"]]
    return read
