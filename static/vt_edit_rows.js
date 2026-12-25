/* static/vt_edit_rows.js - the Edit rows pane of the Atlas control panel,
 * registered on the pane seam of static/voyager_tools.js.
 *
 * T20261104-170721: the table used to carry a position chip, a RENAME
 * button and a process checkbox on every one of its 390 rows. This pane
 * is their one admin replacement: find a row by its exact readable id
 * (GET /api/edit-row?readable_id=), then rename it or flip whether
 * Voyager 1 processes it (POST /api/edit-row), both through
 * voyagertools/views.py's own registry.rename_id and registry.upsert
 * calls, the same validation atlas_views.py's POST /atlas/api/edit
 * applies to the same two fields. The processing order editor stays on
 * the Atlas edit pane; this pane never reorders anything.
 *
 * 2026-11-05: the table's own per-row DELETE button moved here too, the
 * same reason as the RENAME button (one admin control almost nobody used
 * per row, crowding the id cell for every row instead). Delete goes
 * through POST /api/edit-row/delete, which calls registry.delete_row,
 * the same function atlas_views.py's POST /atlas/api/delete calls for
 * the table's own delete.
 *
 * The pure helpers (esc, seasonWord, rowFoundLine, renameConfirmLines,
 * deleteConfirmLines, editRowBody) are exported to node through
 * module.exports for tests/test_edit_rows_pins.py.
 */
(function () {
  "use strict";

  /* ---- pure helpers (exported to node) ----------------------------------------- */

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  // seasonWord: the same two words the atlas matrix shows (2026-10-05
  // notation design; atlas.js's own seasonWord), so a season token reads
  // the same here as it does on the board this pane corrects rows for.
  function seasonWord(token) {
    if (token === "_pbl") return "Post bleaching";
    if (token === "ann") return "Annual";
    return String(token || "");
  }

  // rowFoundLine(row): the one-sentence confirmation an admin reads before
  // acting on a row, so a typo in the readable id never gets edited by
  // mistake ("Meri Shoal (MRS) transect T1, 2023 Annual."). row carries
  // site, site_name, transect, year and season_token as the GET answers.
  function rowFoundLine(row) {
    if (!row) return "";
    var where = row.site_name ? row.site_name + " (" + row.site + ")" : String(row.site || "");
    var season = seasonWord(row.season_token);
    var when = season ? String(row.year || "") + " " + season : String(row.year || "");
    return (where + " transect " + String(row.transect || "") + ", " + when).trim().replace(/,\s*$/, "") + ".";
  }

  // renameConfirmLines(oldId, newId): the dialog's own sentences, kept as
  // pure text so a test pins the exact warning without a DOM (the same
  // warning atlas.js's commitRename shows for the table's own rename,
  // since folders on disk follow neither tool's edit).
  function renameConfirmLines(oldId, newId) {
    return [
      "Rename " + oldId + " to " + newId + "?",
      "Folders and files already written under the old id keep their names on disk, including the frames " +
        "folder: rename it by hand before reprocessing, or step 1 will not find the frames.",
      "The registry row, its events and its snapshot directory move to the new id.",
    ];
  }

  // deleteConfirmLines(id): the delete dialog's own sentences, kept as pure
  // text so a test pins the exact warning without a DOM (the same facts
  // atlas.js's own delete confirm lists for the table's delete).
  function deleteConfirmLines(id) {
    return [
      "Delete " + id + "?",
      "The row leaves the registry; VICARIUS keeps its history in events.csv and a copy in deleted_rows.csv.",
      "Its snapshot folder moves under snapshots/_deleted; every video, processing folder and output on the " +
        "server and on this machine stays exactly where it is.",
    ];
  }

  // editRowBody: the POST /api/edit-row body for either field this pane
  // writes, exactly the shape the route and atlas_views.api_edit's own
  // POST /atlas/api/edit both read (readable_id, field, value, initials).
  function editRowBody(readableId, field, value, initials) {
    return { readable_id: readableId, field: field, value: value, initials: initials };
  }

  // deleteRowBody: the POST /api/edit-row/delete body, exactly the shape
  // api_edit_row_delete reads (readable_id, initials).
  function deleteRowBody(readableId, initials) {
    return { readable_id: readableId, initials: initials };
  }

  var helpers = {
    esc: esc, seasonWord: seasonWord, rowFoundLine: rowFoundLine,
    renameConfirmLines: renameConfirmLines, deleteConfirmLines: deleteConfirmLines,
    editRowBody: editRowBody, deleteRowBody: deleteRowBody,
  };
  if (typeof module === "object" && module && module.exports) module.exports = helpers;
  if (typeof window === "undefined") return;

  /* ---- the pane ------------------------------------------------------------------ */

  function register(key, init) {
    var vt = window.VoyagerTools = window.VoyagerTools || {};
    if (typeof vt.registerPane === "function") vt.registerPane(key, init);
    else (vt._pendingPanes = vt._pendingPanes || []).push([key, init]);
  }

  register("editrows", function (ctx) {
    var el = {
      find: ctx.q("er-find"), findBtn: ctx.q("er-find-btn"), findResult: ctx.q("er-find-result"),
      rowBox: ctx.q("er-row"), rowState: ctx.q("er-row-state"),
      rename: ctx.q("er-rename"), renameBtn: ctx.q("er-rename-btn"),
      process: ctx.q("er-process"), processWord: ctx.q("er-process-word"),
      deleteBtn: ctx.q("er-delete-btn"),
      result: ctx.q("er-result"),
    };
    var st = { row: null, saving: false };

    // showRow(row): fills the found-row fields, or hides them and clears
    // the stale rename/process values when the lookup found nothing (a
    // fresh search after a rename must never show the old id's inputs).
    function showRow(row) {
      st.row = row;
      el.rowBox.hidden = !row;
      if (!row) { el.rename.value = ""; el.process.checked = false; return; }
      el.rename.value = row.readable_id;
      el.process.checked = String(row.process || "").toLowerCase() === "true";
      el.processWord.textContent = el.process.checked ? "On" : "Off";
      el.rowState.textContent = rowFoundLine(row) +
        (row.running ? " Locked while it is processing right now." : "");
      el.rename.disabled = !!row.running;
      el.process.disabled = !!row.running;
      el.renameBtn.disabled = !!row.running;
      el.deleteBtn.disabled = !!row.running;
    }

    function find() {
      var id = (el.find.value || "").trim();
      if (!id) { ctx.setResult(el.findResult, "Type a readable id first.", "error"); return; }
      ctx.setResult(el.findResult, "");
      ctx.setResult(el.result, "");
      ctx.busy(el.findBtn, true);
      ctx.api("/api/edit-row?readable_id=" + encodeURIComponent(id)).then(function (res) {
        ctx.busy(el.findBtn, false);
        if (ctx.isRelocked()) return;
        if (!res.ok) { showRow(null); ctx.fail(el.findResult, res); return; }
        ctx.setResult(el.findResult, "");
        showRow(res.data.row);
      });
    }

    function save(field, value, pending) {
      var initials = ctx.initials(el.result);
      if (!initials || !st.row || st.saving) return;
      st.saving = true;
      ctx.setResult(el.result, "");
      ctx.api("/api/edit-row", { method: "POST", body: editRowBody(st.row.readable_id, field, value, initials) })
        .then(function (res) {
          st.saving = false;
          if (ctx.isRelocked()) return;
          if (!res.ok) {
            ctx.fail(el.result, res);
            if (field === "process" && st.row) el.process.checked = String(st.row.process || "").toLowerCase() === "true";
            return;
          }
          showRow(res.data.row);
          ctx.setResult(el.result, field === "readable_id"
            ? "Renamed to " + res.data.row.readable_id + "."
            : (pending ? "On." : "Off."));
        });
    }

    function rename() {
      if (!st.row) return;
      var newId = (el.rename.value || "").trim();
      if (!newId || newId === st.row.readable_id) return;
      var oldId = st.row.readable_id;
      ctx.confirmDialog({
        title: "Rename " + oldId + "?", lines: renameConfirmLines(oldId, newId),
        okLabel: "Rename",
      }).then(function (ok) { if (ok) save("readable_id", newId); });
    }

    // doDelete(id): POST /api/edit-row/delete, then clear the pane so a
    // stale found row (and its now-wrong Rename and process fields) never
    // lingers after the id it described is gone.
    function doDelete(id) {
      var initials = ctx.initials(el.result);
      if (!initials || st.saving) return;
      st.saving = true;
      ctx.setResult(el.result, "");
      ctx.api("/api/edit-row/delete", { method: "POST", body: deleteRowBody(id, initials) }).then(function (res) {
        st.saving = false;
        if (ctx.isRelocked()) return;
        if (!res.ok) { ctx.fail(el.result, res); return; }
        ctx.setResult(el.result, "Deleted " + id + ".");
        el.find.value = "";
        showRow(null);
      });
    }

    function remove() {
      if (!st.row) return;
      var id = st.row.readable_id;
      ctx.confirmDialog({
        title: "Delete " + id + "?", lines: deleteConfirmLines(id),
        okLabel: "Delete this row",
      }).then(function (ok) { if (ok) doDelete(id); });
    }

    el.findBtn.addEventListener("click", find);
    el.find.addEventListener("keydown", function (e) {
      if (e.key === "Enter") { e.preventDefault(); find(); }
    });
    el.renameBtn.addEventListener("click", rename);
    el.deleteBtn.addEventListener("click", remove);
    el.process.addEventListener("change", function () {
      var on = el.process.checked;
      el.processWord.textContent = on ? "On" : "Off";
      save("process", on, on);
    });

    return function load() { /* the pane starts empty until a row is found; nothing to preload */ };
  });
})();
