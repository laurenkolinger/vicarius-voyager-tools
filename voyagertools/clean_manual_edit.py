#!/usr/bin/env python3
"""
Module: voyagertools/clean_manual_edit.py
Purpose: The clean manual edit run tool (program spec section 7, tool 3;
         chain program C section 5.3; hardening finding F14): the summary of
         each unfinished manual edit project the page lists. The cancel
         itself is the manual edit module's one cancel
         (manualedit.transfers.cancel_job with prune=True), which the route
         in views.py calls, so the walkthrough's Cancel project and this
         page's Cancel and prune judge a project by one rule and remove a
         bench folder only through the manual edit bench removal.
         For a project on the new places (a job record with layout_version
         2), bench_fence() holds every folder the prune would remove to the
         one bench the path library gives the job, <processing place>/
         manual_edit/<job folder>/<SITE>_<T#>_3D, and the page offers no
         Cancel while any folder is not provably that.
Inputs:  a manual edit job record, the tail of its log, the one cancel's
         refusal sentence and its prune plan (manualedit.transfers
         cancel_refusal and prune_plan); for the fence, the path library and
         the 3D places settings.
Outputs: a plain summary dict for the page. Nothing here writes.
"""
from __future__ import annotations

import os
import posixpath
from collections.abc import Callable, Mapping

from . import clean_workbench as cw

HISTORY_TAIL = 8
# The phase history reason the one cancel records for a cancel from this page.
CANCEL_REASON = "cancelled from the Atlas control panel"
ROW_KEYS = ("readable_id", "site", "site_name", "transect", "local_path", "shelf_location")
HISTORY_KEYS = ("phase", "at", "by", "reason")
MANUAL_EDIT_STAGE = "manual_edit"     # layout3d.LOCAL_STAGES: the job benches of the new places
JOB_FOLDER_KEY = "job_folder"


def _require_job(job) -> Mapping:
    """`job` as a mapping with a job_id and a phase.

    Raises:
        TypeError: when it is not a manual edit job record.
    """
    if not isinstance(job, Mapping) or not isinstance(job.get("job_id"), str) or not isinstance(job.get("phase"), str):
        raise TypeError("job must be a manual edit job record (a dict with job_id and phase)")
    return job


def _require_plan(plan) -> list:
    """The prune plan as a list of {folder, local_path, keep} mappings.

    Raises:
        TypeError: when it is not a list of mappings.
    """
    if not isinstance(plan, list) or any(not isinstance(entry, Mapping) for entry in plan):
        raise TypeError("plan must be a list of {folder, local_path, keep} entries (manualedit.transfers.prune_plan)")
    return plan


def _job_transects(job: Mapping) -> set:
    """The <SITE>_<T#> names of the job's rows."""
    names = set()
    for row in job.get("rows") or []:
        if isinstance(row, Mapping) and row.get("site") and row.get("transect"):
            names.add(f"{row['site']}_{row['transect']}")
    return names


def bench_fence(layout, settings, places_error: str = "") -> Callable[[Mapping, str], str]:
    """A test `(job, folder) -> sentence` that is "" only for a folder the prune may remove.

    A job on the old places answers "" (its bench is judged as before). A job
    on the new places needs readable settings, an edit_bench that is exactly
    layout.local_stage_folder(settings, "manual_edit", <job folder>), and a
    folder exactly <that bench>/<SITE>_<T#>_3D of one of its rows, with no
    '..' part and no link from the processing place down to it.
    """
    def fence(job: Mapping, folder: str) -> str:
        try:
            if cw.layout_of(job) != cw.LAYOUT_NEW_PLACES:
                return ""
        except cw.NewPlacesRefused as exc:
            return str(exc)
        if settings is None:
            return cw.places_error_sentence(places_error)
        try:
            bench = cw._norm(layout.local_stage_folder(settings, MANUAL_EDIT_STAGE, job.get(JOB_FOLDER_KEY)).path)
            asked = cw._require_plain_path(folder)
        except (layout.LayoutError, cw.NewPlacesRefused, TypeError, ValueError) as exc:
            return f"{folder!r} cannot be shown to be on this project's own bench: {str(exc).rstrip('.')}."
        recorded = job.get("edit_bench")
        if not isinstance(recorded, str) or cw._norm(recorded) != bench:
            shown = recorded if isinstance(recorded, str) and recorded.strip() else repr(recorded)
            return f"The project records its bench as {shown}, but the places settings give {bench}."
        names = {posixpath.join(bench, name + cw.PROJECT_SUFFIX) for name in _job_transects(job)}
        if asked not in names:
            return (f"{asked} is not a folder of this project's own bench {bench}; the prune removes only "
                    f"<SITE>_<T#>_3D of its own rows.")
        top = cw._local_root(settings, cw.LOCAL_PROCESSING_PLACE)
        link = cw.first_link(top, asked) if top else asked
        if link is not None:
            return f"{link} is a link, so {asked} cannot be shown to be on {bench}."
        return ""
    return fence


def summarise(job, tail_lines=None, refusal: str = "", plan=None,
              fence: Callable[[Mapping, str], str] | None = None) -> dict:
    """What the tool page shows for one unfinished job.

    Parameters:
        job: the job record.
        tail_lines: the last lines of the job log.
        refusal: the one cancel's sentence when it refuses now ("" when the
            project can be cancelled).
        plan: manualedit.transfers.prune_plan(job): each bench folder with
            the sentence that keeps it, or "" when Cancel and prune removes it.
        fence: bench_fence(...), asked of each removed entry's local_path; a folder it refuses turns the summary's
            refusal into its sentence, so the page offers no Cancel. None
            keeps today's summary exactly.

    Returns:
        {job_id, phase, created_by, created_at, edit_bench, rows: [{readable_id,
         site, site_name, transect, local_path, shelf_location}], history:
         [last HISTORY_TAIL entries], log_tail, prune_targets (the folders
         Cancel and prune removes), prune_kept (the sentences of the folders
         it keeps), refusal, can_cancel}.

    Raises:
        TypeError: for a record that is not a job, a refusal that is not
            text, or a plan that is not a list of entries.
    """
    job = _require_job(job)
    if not isinstance(refusal, str):
        raise TypeError(f"refusal must be a string, got {type(refusal).__name__}")
    entries = _require_plan([] if plan is None else plan)
    history = [h for h in (job.get("phase_history") or []) if isinstance(h, Mapping)]
    removed = [entry for entry in entries if not entry.get("keep")]
    targets = [str(entry.get("folder") or "") for entry in removed]
    if fence is not None and not refusal:
        paths = (str(entry.get("local_path") or "") for entry in removed)
        refusal = next((why for why in (fence(job, path) for path in paths) if why), "")
    return {
        "job_id": job["job_id"], "phase": job["phase"],
        "created_by": str(job.get("created_by") or ""), "created_at": str(job.get("created_at") or ""),
        "edit_bench": str(job.get("edit_bench") or ""),
        "rows": [{key: str(row.get(key) or "") for key in ROW_KEYS}
                 for row in (job.get("rows") or []) if isinstance(row, Mapping)],
        "history": [{key: str(h.get(key) or "") for key in HISTORY_KEYS} for h in history[-HISTORY_TAIL:]],
        "log_tail": list(tail_lines or []),
        "prune_targets": targets,
        "prune_kept": [str(entry["keep"]) for entry in entries if entry.get("keep")],
        "refusal": refusal, "can_cancel": not refusal,
    }


__all__ = ["HISTORY_TAIL", "CANCEL_REASON", "bench_fence", "summarise"]
