"""
Module: blackbox/host/testhost.py
Purpose: The throwaway host the black-box kit starts. It builds the panel's
         smoke-test host (standalone_app.create_app) with a PIN made at run
         time, replaces every seam of the panel that reaches outside the run
         folder with a stand-in, and adds control routes under /_testhost
         for the tests. A stand-in either records the call and answers a
         fixed value, or records it and refuses, so no test can reach the
         registry, the manual edit job files, the driver's nas.yaml, the
         storage server, the parameter sets' git, Metashape, or a folder on
         the Workbench. The host refuses to start on a platform tree that
         is not empty, and when the panel has a seam this file has not
         decided on.
Inputs:  argv[1] the port; environment VICARIUS_ROOT, BB_PIN_FILE,
         BB_PROMPTS_DOC, BB_PARAMS_CHECKOUT, VICARIUS_LOCKS_PATH (all inside
         the run folder); optional BB_BATCH_RECORDS and BB_WORKING_COPIES,
         each a JSON list in the run folder that the batch_records and
         working_copies stand-ins answer (an empty list when unset).
Outputs: an HTTP server on 127.0.0.1. /_testhost/ping answers ok;
         /_testhost/lock?on=1|0 writes the lock file; /_testhost/calls lists
         every stand-in call; /_testhost/seams lists which seams are
         stand-ins and which are left as built; /_testhost/probe/<seam>
         calls one stand-in and says what it did.
"""
from __future__ import annotations

import importlib.util
import json
import os
import secrets
import shutil
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(SRC))

from flask import jsonify, request  # noqa: E402

from voyagertools import paramsstore as ps  # noqa: E402
from voyagertools import rewind, views  # noqa: E402

CALLS: list[dict] = []
HOST = "127.0.0.1"
STAND_IN_MARK = "kit_stand_in"
KIT_REFUSAL_STATUS = 503
HTTP_CONFLICT = 409
# Seams that record the call and refuse: the registry, the scale backfill
# tool, the manual edit job files, the folder snapshots (the remote one
# opens an SSH session to the storage server) and the Shelf folder rename
# over SSH.
REFUSED_SEAMS = ("registry", "scale_backfill", "job_store", "local_snapshot", "remote_snapshot",
                 "archive_shelf_output")
# The Voyager 1 rewind moves folders with shutil.move, a default argument of
# rewind.apply and rewind.spot_redo and not a seam of the panel; the host
# replaces that default with a refusing stand-in of this name.
REWIND_MOVE = "rewind.move"
REWIND_MOVERS = ("apply", "spot_redo")
# Seams left as the panel builds them, because none reaches outside the run
# folder on its own: is_locked reads the lock file the profile puts in the
# run folder; is_admin reads the session; now_iso reads the clock;
# active_jobs and stage_layout read only through job_store and nas_config,
# which are stand-ins; recover_uploads and recover_restarts do nothing in an
# app that does not mount the manual edit module, and this host does not.
LOCAL_SEAMS = ("is_locked", "is_admin", "now_iso", "active_jobs", "stage_layout", "recover_uploads",
               "recover_restarts")
PROBE_PATH = "/kit/probe/a-path-that-exists-nowhere"
# The store check's inputs. The kit has no 3D places settings (the platform
# tree is empty), so every build on the new places is refused with the
# places sentence; the batch records and the working copy lines come from
# the run folder's JSON files when the profile names them.
KIT_NO_PLACES = "the kit host has no 3D places settings"
INPUT_FILES = {"batch_records": "BB_BATCH_RECORDS", "working_copies": "BB_WORKING_COPIES"}


def _env_path(name: str) -> Path:
    """A required environment path; the host refuses to start without it."""
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"testhost: {name} is not set")
    return Path(value)


def _stand_in(fn):
    """Mark a callable as one of the kit's stand-ins and return it."""
    setattr(fn, STAND_IN_MARK, True)
    return fn


def _is_stand_in(fn) -> bool:
    """Whether a callable carries the kit's stand-in mark."""
    return getattr(fn, STAND_IN_MARK, False) is True


def _recorder(name: str, result=None):
    """A stand-in that records its name and arguments and returns a fixed result."""
    def stand_in(*args, **kwargs):
        CALLS.append({"seam": name, "args": [repr(a)[:80] for a in args]})
        return result
    return _stand_in(stand_in)


def _refuser(name: str):
    """A stand-in for a seam no kit test may reach.

    It records the call, then refuses with the panel's own RequestError, so a
    route that reaches it answers one JSON sentence with status 503 and goes
    no further.
    """
    def stand_in(*args, **kwargs):
        CALLS.append({"seam": name, "args": [repr(a)[:80] for a in args]})
        raise views.RequestError(f"The kit host has no {name}; the call was recorded and refused.",
                                 KIT_REFUSAL_STATUS)
    return _stand_in(stand_in)


class RefusingDriver:
    """A driver client that records any use and answers nothing real."""

    def __getattr__(self, name):
        def call(*args, **kwargs):
            CALLS.append({"seam": f"driver.{name}", "args": []})
            raise RuntimeError("no driver in the kit")
        return call


def _json_list_input(name: str, env: str):
    """A stand-in answering the JSON list in the file `env` names, or [] when it is unset; each call is recorded.

    Raises (when called):
        SystemExit: the file does not hold a JSON list.
    """
    def stand_in(*args, **kwargs):
        CALLS.append({"seam": name, "args": []})
        if not os.environ.get(env):
            return []
        path = _env_path(env)
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise SystemExit(f"testhost: {path} does not hold a JSON list")
        return data
    return _stand_in(stand_in)


def _refusing_git(*args, **kwargs):
    """The parameter store's git runner: never runs git, records the call."""
    CALLS.append({"seam": "git", "args": [repr(a)[:80] for a in args]})
    raise RuntimeError("no git in the kit")


def refuse_platform_tree() -> None:
    """Stop the host unless the platform root is the empty tree the profile makes.

    Raises:
        SystemExit: VICARIUS_ROOT is not set, is not the root the panel read
            at import, or holds a registry library, a driver clone or a
            manual edit clone (a real platform tree).
    """
    root = _env_path("VICARIUS_ROOT")
    if views.VICARIUS_ROOT != root:
        raise SystemExit(f"testhost: the panel reads {views.VICARIUS_ROOT}, not VICARIUS_ROOT {root}")
    found = [str(p) for p in (views.REGISTRY_LIB_DIR, views.DRIVER_CLONE, views.MANUAL_EDIT_CLONE) if p.exists()]
    if found:
        raise SystemExit(f"testhost: VICARIUS_ROOT holds a platform tree ({', '.join(found)}); "
                         "the kit runs only on an empty one")


def guard_rewind_moves() -> None:
    """Replace shutil.move, the folder mover of the Voyager 1 rewind, with a refusing stand-in.

    The mover is the last default argument of rewind.apply and
    rewind.spot_redo, bound when rewind.py is read, and the panel's routes
    never pass another.

    Raises:
        SystemExit: the last default of either function is no longer
            shutil.move, so the host cannot tell where the mover went.
    """
    mover = _refuser(REWIND_MOVE)
    for name in REWIND_MOVERS:
        fn = getattr(rewind, name)
        defaults = fn.__defaults__ or ()
        if not defaults or defaults[-1] is not shutil.move:
            raise SystemExit(f"testhost: rewind.{name} no longer ends on move_fn=shutil.move; "
                             "decide how the kit replaces its mover")
        fn.__defaults__ = defaults[:-1] + (mover,)


def rewind_mover(name: str):
    """The folder mover rewind.<name> uses when a route calls it."""
    return (getattr(rewind, name).__defaults__ or (None,))[-1]


def wire_stand_ins() -> None:
    """Replace every seam of the panel that reaches outside the run folder with a stand-in.

    Raises:
        SystemExit: the panel has a seam that is neither replaced here nor
            named in LOCAL_SEAMS, so a new seam cannot reach production
            through this host unnoticed.
    """
    d = views.deps
    checkout = _env_path("BB_PARAMS_CHECKOUT")
    d.params_store = _stand_in(lambda: ps.ParamsStore(checkout, run_git=_refusing_git))
    d.driver_client = _stand_in(lambda: RefusingDriver())
    d.rmtree = _recorder("rmtree")
    d.run_chunk = _recorder("run_chunk", {})
    d.append_processing_log = _recorder("append_processing_log")
    d.record_setting = _recorder("record_setting", "2026-01-01T00:00:00-04:00")
    d.workbench_roots = _stand_in(lambda: [])
    d.manual_edit_deps = _stand_in(lambda: None)
    d.prompts_doc = _stand_in(lambda: _env_path("BB_PROMPTS_DOC"))
    d.site_name = _stand_in(lambda code: "")
    d.place_share = _stand_in(lambda name: "")
    d.nas_config = _recorder("nas_config", {})
    d.places = _recorder("places", (None, None, KIT_NO_PLACES))
    for name, env in INPUT_FILES.items():
        setattr(d, name, _json_list_input(name, env))
    for name in REFUSED_SEAMS:
        setattr(d, name, _refuser(name))
    guard_rewind_moves()
    undecided = sorted(name for name, fn in vars(d).items() if not _is_stand_in(fn) and name not in LOCAL_SEAMS)
    if undecided:
        raise SystemExit(f"testhost: the panel has seams the kit has not decided on: {', '.join(undecided)}")


def seam_census() -> dict:
    """Which seams are stand-ins, which are left as built, and whether the rewind movers are replaced."""
    d = views.deps
    return {"stand_ins": sorted(name for name, fn in vars(d).items() if _is_stand_in(fn)),
            "local": sorted(name for name, fn in vars(d).items() if not _is_stand_in(fn)),
            "rewind_move": {name: _is_stand_in(rewind_mover(name)) for name in REWIND_MOVERS}}


def probe_stand_in(name: str) -> tuple[dict, int]:
    """Call one stand-in with a path that exists nowhere and say what it did.

    Parameters:
        name: a seam of the panel, or REWIND_MOVE.
    Returns:
        (body, status). Anything that is not a stand-in is answered 409 and
        never called, so a probe cannot run production code.
    """
    target = rewind_mover(REWIND_MOVERS[0]) if name == REWIND_MOVE else vars(views.deps).get(name)
    if not _is_stand_in(target):
        return {"seam": name, "error": "not a stand-in; not called"}, HTTP_CONFLICT
    before = len(CALLS)
    try:
        target(PROBE_PATH)
    except views.RequestError as exc:
        return {"seam": name, "refused": True, "status": exc.status, "error": str(exc),
                "recorded": [call["seam"] for call in CALLS[before:]]}, 200
    return {"seam": name, "refused": False, "status": None, "error": "",
            "recorded": [call["seam"] for call in CALLS[before:]]}, 200


def build_app():
    """The panel's host with a throwaway PIN, stand-ins and the control routes."""
    spec = importlib.util.spec_from_file_location("vt_standalone", SRC / "standalone_app.py")
    standalone = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(standalone)
    refuse_platform_tree()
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

    @app.route("/_testhost/seams")
    def seams():
        """Which seams are stand-ins and which are left as built."""
        return jsonify(seam_census())

    @app.route("/_testhost/probe/<name>", methods=["POST"])
    def probe(name):
        """Call one stand-in and report it; a seam that is not a stand-in is never called."""
        body, status = probe_stand_in(name)
        return jsonify(body), status

    return app


if __name__ == "__main__":
    port = int(sys.argv[1])
    build_app().run(host=HOST, port=port, debug=False, use_reloader=False)
