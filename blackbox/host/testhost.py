"""
Module: blackbox/host/testhost.py
Purpose: The throwaway host the black-box kit starts. It builds the panel's
         smoke-test host (standalone_app.create_app) with a PIN made at run
         time, replaces every outward seam with a stand-in that records the
         call, and adds control routes under /_testhost for the tests.
Inputs:  argv[1] the port; environment BB_PIN_FILE, BB_PROMPTS_DOC,
         BB_PARAMS_CHECKOUT, VICARIUS_LOCKS_PATH (all inside the run folder).
Outputs: an HTTP server on 127.0.0.1. /_testhost/ping answers ok;
         /_testhost/lock?on=1|0 writes the lock file; /_testhost/calls lists
         every stand-in call (it must stay empty).
"""
from __future__ import annotations

import importlib.util
import json
import os
import secrets
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(SRC))

from flask import jsonify, request  # noqa: E402

from voyagertools import paramsstore as ps  # noqa: E402
from voyagertools import views  # noqa: E402

CALLS: list[dict] = []
HOST = "127.0.0.1"


def _env_path(name: str) -> Path:
    """A required environment path; the host refuses to start without it."""
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"testhost: {name} is not set")
    return Path(value)


def _recorder(name: str, result=None):
    """A stand-in that records its name and arguments and returns a fixed result."""
    def stand_in(*args, **kwargs):
        CALLS.append({"seam": name, "args": [repr(a)[:80] for a in args]})
        return result
    return stand_in


class RefusingDriver:
    """A driver client that records any use and answers nothing real."""

    def __getattr__(self, name):
        def call(*args, **kwargs):
            CALLS.append({"seam": f"driver.{name}", "args": []})
            raise RuntimeError("no driver in the kit")
        return call


def _refusing_git(*args, **kwargs):
    """The parameter store's git runner: never runs git, records the call."""
    CALLS.append({"seam": "git", "args": [repr(a)[:80] for a in args]})
    raise RuntimeError("no git in the kit")


def wire_stand_ins() -> None:
    """Replace every outward seam of the panel with a recorder."""
    d = views.deps
    checkout = _env_path("BB_PARAMS_CHECKOUT")
    d.params_store = lambda: ps.ParamsStore(checkout, run_git=_refusing_git)
    d.driver_client = lambda: RefusingDriver()
    d.rmtree = _recorder("rmtree")
    d.run_chunk = _recorder("run_chunk", {})
    d.append_processing_log = _recorder("append_processing_log")
    d.record_setting = _recorder("record_setting", "2026-01-01T00:00:00-04:00")
    d.workbench_roots = lambda: []
    d.manual_edit_deps = lambda: None
    d.prompts_doc = lambda: _env_path("BB_PROMPTS_DOC")


def build_app():
    """The panel's host with a throwaway PIN, stand-ins and the control routes."""
    spec = importlib.util.spec_from_file_location("vt_standalone", SRC / "standalone_app.py")
    standalone = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(standalone)
    pin = secrets.token_hex(8)
    _env_path("BB_PIN_FILE").write_text(pin, encoding="utf-8")
    wire_stand_ins()
    app = standalone.create_app(admin_pin=pin)
    locks = _env_path("VICARIUS_LOCKS_PATH")

    @app.route("/_testhost/ping")
    def ping():
        """Answer ok."""
        return jsonify({"ok": True})

    @app.route("/_testhost/lock", methods=["POST"])
    def lock():
        """Write the lock file the panel reads: on=1 locks this module, on=0 unlocks it."""
        on = request.args.get("on") == "1"
        locks.write_text(json.dumps({"locks": {views.MODULE_SLUG: {"locked": on}}}), encoding="utf-8")
        return jsonify({"locked": on})

    @app.route("/_testhost/calls")
    def calls():
        """Every stand-in call so far."""
        return jsonify({"calls": CALLS})

    return app


if __name__ == "__main__":
    port = int(sys.argv[1])
    build_app().run(host=HOST, port=port, debug=False, use_reloader=False)
