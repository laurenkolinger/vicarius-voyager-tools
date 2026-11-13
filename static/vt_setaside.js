/* static/vt_setaside.js - the timepoint states and the admin's controls in the
 * review pane of the Atlas control panel (set a timepoint aside, task R1).
 *
 * window.VoyagerToolsSetAside = { blockHtml, rowsOf, reasonsLine, bind, TIPS, LINES, resetDrafts }.
 *
 *   blockHtml(dossier, chunks, opts)  one row per timepoint of the transect with its state (ordinary,
 *       flagged by the editor with the reason, set aside with the note, lifted), and for an admin Set
 *       aside, Clear the flag and Lift the mark. chunks is the answer of the manual edit module's
 *       GET .../set-aside, or null when it could not be read (the rows then come from the dossier's
 *       left_out and carry no controls). opts = {canSetAside, refusal, error}.
 *   rowsOf(dossier, chunks)           the rows blockHtml draws: {label, kind, reason, note, by, at}.
 *   reasonsLine(checks)               "Admin review: a check failed; a timepoint is flagged." from the
 *       checks record's reasons, or "" when it names none.
 *   bind(root, ctx)                   reads the marks, draws the block into root and wires its controls.
 *       ctx = {jobId, psx, request(url, init), projectUrl(leaf), initials(), guard(answer), dossier(),
 *       onChange()}; request resolves {status, body} and never rejects; guard returns true when the
 *       answer is a locked admin session (the pane shows its own relock line); onChange asks the pane
 *       to read the review record again. Returns {reload()}.
 *
 * Requests, as the module's routes of the plan (interface I2) take them:
 *   GET  /manual-edit/api/jobs/<job>/projects/<psx>/set-aside
 *   POST .../set-aside        {label, note, initials}
 *   POST .../set-aside/lift   {label, note, initials}
 *   POST .../flag/clear       {label, initials}
 * Every string from a person or the server goes through esc(). A note typed and not sent is kept in
 * DRAFTS, so a redraw never loses it. A status is a chip, never a button; a control that cannot be
 * used is drawn disabled (the stylesheet removes its pointer).
 *
 * The block follows the manual edit walkthrough: a flagged timepoint shows its reason once, as the start of
 * its note box; a timepoint that is not flagged shows only a Set aside link, which opens its note box (and
 * a Cancel that closes it again).
 */
(function () {
  "use strict";

  var HTTP_OK = 200;
  var HTTP_UNAUTHORIZED = 401;
  var TEXT_MAX = 2000;
  var REASON_ORDER = ["failed", "flagged", "returned"];

  // Tooltips: a control opens with an imperative, what the system does next has VICARIUS as its
  // subject, and none opens with "You". The strings equal the manual edit page's admin block (static/manual_edit_setaside.js).
  var TIPS = {
    head: "An admin sets a timepoint aside when it cannot be edited to pass. VICARIUS leaves it out of the checks, Rescale, Align chunks, Voyager 2, VIGIL and VANGUARD, and the atlas shows it in red.",
    flaggedChip: "An editor flagged this timepoint. It is left out of the steps and the checks until an admin acts.",
    setAsideChip: "An admin set this timepoint aside; it is not a true replicate and no later step uses it.",
    liftedChip: "An admin lifted the set-aside mark. VICARIUS keeps this timepoint out of Voyager 2 and VIGIL until Mark done has checked it.",
    note: "Type why this timepoint is set aside, up to 2,000 characters. VICARIUS shows the note in the checks window and in the atlas.",
    flaggedNote: "Edit the note; it starts as the editor's reason, up to 2,000 characters. VICARIUS shows the note in the checks window and in the atlas.",
    asideOpen: "Press to write a note and set this timepoint aside. VICARIUS asks for the note first.",
    setAside: "Press to set this timepoint aside with the note. VICARIUS records your initials and the note in the atlas record.",
    clearFlag: "Press to clear the flag. VICARIUS puts this timepoint back in the checks.",
    liftNote: "Type why the mark is lifted. VICARIUS keeps the note in the notes history of this timepoint.",
    lift: "Press to lift the mark. VICARIUS keeps this timepoint out of Voyager 2 and VIGIL until Mark done has checked it."
  };

  var LINES = {
    flagged: "Flagged by {by}: {reason}",
    flaggedBy: "Flagged by {by}",
    setAside: "Set aside by {by}: {note}",
    lifted: "Mark lifted by {by}: {note}",
    keepsReview: "Mark done keeps this transect in admin review while a timepoint is flagged.",
    waits: "Waits for {run}, which is running now.",
    waitRun: "the check again",
    noInitials: "Type your initials first.",
    noNote: "Type a note first.",
    failed: "The server did not answer ({status}); try again.",
    loading: "Reading the timepoints...",
    admin: "Switch on admin mode to set a timepoint aside or lift a mark."
  };

  var HEADING = "Flagged and set-aside timepoints";
  var WORDS = { ordinary: "ordinary", flagged: "flagged", setAside: "set aside", lifted: "mark lifted" };
  var ROLES = { ordinary: "role-empty", flagged: "role-attention", setAside: "role-failed", lifted: "role-planned" };
  var CHIP_TIPS = { flagged: TIPS.flaggedChip, setAside: TIPS.setAsideChip, lifted: TIPS.liftedChip };
  var REASON_WORDS = { failed: "a check failed", flagged: "a timepoint is flagged", returned: "an admin sent it back" };
  var LEFT_OUT_KINDS = { flagged: "flagged", set_aside: "setAside" };

  // Typed and not yet sent, keyed "<job>|<psx>|<label>".
  var DRAFTS = {};
  // The timepoints whose note box an admin opened with Set aside and has not sent or cancelled, same keys.
  var OPENED = {};

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function fill(template, values) {
    return template.replace(/\{(\w+)\}/g, function (all, key) { return values[key] == null ? "" : String(values[key]); });
  }
  function isObject(value) { return !!value && typeof value === "object" && !Array.isArray(value); }
  function listOf(value) { return Array.isArray(value) ? value : []; }
  function text(value) { return typeof value === "string" && value.trim() ? value : ""; }
  function stamp(iso) {
    var shown = String(iso || "").replace("T", " ").slice(0, 16);
    return shown ? shown + " AST" : "";
  }
  function domId(label) { return "vt-sa-note-" + String(label).replace(/[^A-Za-z0-9_-]/g, "-"); }
  function resetDrafts() { DRAFTS = {}; OPENED = {}; }

  /* ---- rows ------------------------------------------------------------------ */

  // The dossier's left_out entry of a label, or null.
  function leftOutOf(dossier, label) {
    var found = listOf(isObject(dossier) ? dossier.left_out : null).filter(function (e) { return isObject(e) && e.label === label; });
    return found.length ? found[0] : null;
  }

  // One row from a read chunk; the dossier's left_out fills what the read does not show yet.
  function rowOf(dossier, chunk) {
    var label = String(chunk.label || "");
    var flag = isObject(chunk.flag) && text(chunk.flag.reason) ? chunk.flag : null;
    var out = leftOutOf(dossier, label);
    var row = { label: label, kind: "ordinary", reason: "", note: "", by: "", at: "" };
    if (chunk.state === "set_aside" && text(chunk.note)) {
      return Object.assign(row, { kind: "setAside", note: chunk.note, by: chunk.by, at: chunk.at });
    }
    if (flag) return Object.assign(row, { kind: "flagged", reason: flag.reason, by: flag.by, at: flag.at });
    if (chunk.state === "lifted" && text(chunk.note)) {
      return Object.assign(row, { kind: "lifted", note: chunk.note, by: chunk.by, at: chunk.at });
    }
    if (out && LEFT_OUT_KINDS[out.kind] && text(out.text)) {
      var kind = LEFT_OUT_KINDS[out.kind];
      return Object.assign(row, { kind: kind, reason: kind === "flagged" ? out.text : "",
                                  note: kind === "setAside" ? out.text : "", by: out.by, at: out.at });
    }
    return row;
  }

  function rowsOf(dossier, chunks) {
    if (Array.isArray(chunks)) return chunks.filter(isObject).map(function (c) { return rowOf(dossier, c); });
    return listOf(isObject(dossier) ? dossier.left_out : null).filter(function (e) {
      return isObject(e) && LEFT_OUT_KINDS[e.kind] && text(e.text);
    }).map(function (e) {
      var kind = LEFT_OUT_KINDS[e.kind];
      return { label: String(e.label || ""), kind: kind, reason: kind === "flagged" ? e.text : "",
               note: kind === "setAside" ? e.text : "", by: e.by, at: e.at };
    });
  }

  /* ---- markup ---------------------------------------------------------------- */

  function glyph(symbol, about, tip) {
    return '<button type="button" class="tip" aria-label="About ' + esc(about) + '" title="' + esc(tip) + '"><span>' +
      symbol + "</span></button>";
  }
  function codeHtml(label) { return '<span class="id code">' + esc(label) + "</span>"; }
  function chipHtml(kind) {
    var title = CHIP_TIPS[kind] ? ' title="' + esc(CHIP_TIPS[kind]) + '"' : "";
    return '<span class="vt-state vt-setaside-state is-' + kind + '"' + title + '><span class="chip ' + ROLES[kind] +
      '" aria-hidden="true"></span><span class="vt-setaside-word">' + esc(WORDS[kind]) + "</span></span>";
  }
  // reasonElsewhere: the flag's reason is the start of the row's note box, so the line leaves it out.
  function lineHtml(row, reasonElsewhere) {
    var flagLine = reasonElsewhere ? LINES.flaggedBy : LINES.flagged;
    var template = row.kind === "flagged" ? flagLine : (row.kind === "setAside" ? LINES.setAside : LINES.lifted);
    var body = fill(template, { by: row.by, note: row.note, reason: row.reason });
    var when = stamp(row.at);
    return '<p class="vt-review-dim vt-setaside-text">' + esc(body) +
      (when ? ' <span class="vt-setaside-when">' + esc(when) + "</span>" : "") + "</p>";
  }
  function buttonHtml(action, label, name, tip, flags) {
    var o = flags || {};
    return '<button type="button" class="btn btn-mini' + (o.primary ? " btn-primary" : "") + '" data-action="' + action +
      '" data-chunk="' + esc(label) + '"' + (o.disabled ? " disabled" : "") + (tip ? ' title="' + esc(tip) + '"' : "") + ">" +
      esc(name) + "</button>";
  }
  function noteHtml(row, value, tip, busy, draftKey) {
    var id = domId(row.label);
    return '<div class="vt-setaside-field"><label for="' + id + '">Note</label> ' + glyph("?", "the note", tip) +
      '<textarea id="' + id + '" class="vt-field vt-review-input vt-setaside-note" rows="2" data-action="note" data-chunk="' + esc(row.label) +
      '" data-draft="' + esc(draftKey) + '" maxlength="' + TEXT_MAX + '"' + (busy ? " disabled" : "") +
      ' title="' + esc(tip) + '">' + esc(value) + "</textarea></div>";
  }
  function draftOr(key, fallback) { return DRAFTS[key] != null ? DRAFTS[key] : fallback; }
  function messageHtml() { return '<p class="vt-setaside-msg" role="status"></p>'; }

  function rowHtml(row, view) {
    var key = view.job + "|" + view.psx + "|" + row.label;
    var head = '<div class="vt-setaside-row" data-chunk="' + esc(row.label) + '">' + codeHtml(row.label) + chipHtml(row.kind);
    if (!view.live) return head + (row.kind === "ordinary" ? "" : lineHtml(row)) + "</div>";
    var busy = view.busy;
    if (row.kind === "setAside") {
      var liftNote = draftOr(key, "");
      return head + lineHtml(row) + noteHtml(row, liftNote, TIPS.liftNote, busy, key) + '<div class="actions">' +
        buttonHtml("lift", row.label, "Lift the mark", TIPS.lift, { disabled: busy || !liftNote.trim() }) + "</div>" + messageHtml() + "</div>";
    }
    if (row.kind === "lifted") return head + lineHtml(row) + "</div>";
    var flagged = row.kind === "flagged";
    if (!flagged && !OPENED[key] && DRAFTS[key] == null) {
      return head + '<span class="vt-setaside-act">' +
        buttonHtml("set-aside-open", row.label, "Set aside", TIPS.asideOpen, { disabled: busy || !view.canSetAside }) +
        "</span></div>";
    }
    var value = draftOr(key, flagged ? row.reason : "");
    return head + (flagged ? lineHtml(row, true) : "") +
      noteHtml(row, value, flagged ? TIPS.flaggedNote : TIPS.note, busy, key) + '<div class="actions">' +
      buttonHtml("set-aside", row.label, "Set aside", TIPS.setAside,
        { primary: true, disabled: busy || !view.canSetAside || !value.trim() }) +
      (flagged ? buttonHtml("flag-clear", row.label, "Clear the flag", TIPS.clearFlag, { disabled: busy || !view.canSetAside })
               : buttonHtml("set-aside-cancel", row.label, "Cancel", "", { disabled: busy })) +
      "</div>" + messageHtml() + "</div>";
  }

  /* blockHtml: "" when there is nothing to show (no read and nothing left out). */
  function blockHtml(dossier, chunks, opts) {
    var o = opts || {};
    var d = isObject(dossier) ? dossier : {};
    var rows = rowsOf(d, chunks);
    if (!rows.length) return "";
    var live = Array.isArray(chunks);
    var busy = d.recheck_open === true;
    var view = { job: String(d.job_id || ""), psx: String(d.psx || ""), live: live, busy: busy,
                 canSetAside: o.canSetAside !== false };
    var html = '<div class="vt-setaside"><div class="vt-list-head"><h3 class="vt-list-title">' + esc(HEADING) + "</h3>" +
      glyph("i", HEADING.toLowerCase(), TIPS.head) + "</div>";
    rows.forEach(function (row) { html += rowHtml(row, view); });
    if (live && rows.some(function (r) { return r.kind === "flagged"; })) {
      html += '<p class="vt-review-dim">' + esc(LINES.keepsReview) + "</p>";
    }
    if (live && o.canSetAside === false && text(o.refusal)) html += '<p class="vt-review-dim">' + esc(o.refusal) + "</p>";
    if (busy) html += '<p class="vt-review-dim">' + esc(fill(LINES.waits, { run: LINES.waitRun })) + "</p>";
    if (text(o.error)) html += '<p class="result result-error">' + esc(o.error) + "</p>";
    return html + "</div>";
  }

  function reasonsLine(checks) {
    var reasons = isObject(checks) ? listOf(checks.reasons) : [];
    var named = REASON_ORDER.filter(function (r) { return reasons.indexOf(r) !== -1; }).map(function (r) { return REASON_WORDS[r]; });
    return named.length ? "Admin review: " + named.join("; ") + "." : "";
  }

  var helpers = { blockHtml: blockHtml, rowsOf: rowsOf, reasonsLine: reasonsLine, TIPS: TIPS, LINES: LINES,
                  resetDrafts: resetDrafts };
  if (typeof module === "object" && module && module.exports) module.exports = helpers;
  if (typeof window === "undefined") return;

  /* ---- the live block ---------------------------------------------------------- */

  function say(root, label, message) {
    var row = root.querySelector('.vt-setaside-row[data-chunk="' + String(label).replace(/["\\]/g, "\\$&") + '"]');
    var line = row ? row.querySelector(".vt-setaside-msg") : null;
    if (line) line.textContent = message;
  }

  function bind(root, ctx) {
    if (!root || !ctx) return { reload: function () { return Promise.resolve(); } };
    var state = root.__vtSetAside || (root.__vtSetAside = { ctx: ctx, read: null, wired: false, reload: null });
    state.ctx = ctx;

    function paint(extra) {
      var read = state.read;
      root.innerHTML = blockHtml(ctx.dossier(), read ? read.chunks : null,
        Object.assign({ canSetAside: read ? read.canSetAside : false, refusal: read ? read.refusal : "" }, extra || {}));
    }

    function reload() {
      return ctx.request(ctx.projectUrl("/set-aside")).then(function (answer) {
        if (ctx.guard && ctx.guard(answer)) return;
        if (answer.status === HTTP_UNAUTHORIZED) { state.read = null; paint({ error: LINES.admin }); return; }
        var body = isObject(answer.body) ? answer.body : {};
        state.read = answer.status === HTTP_OK && Array.isArray(body.chunks)
          ? { chunks: body.chunks, canSetAside: body.can_set_aside === true, refusal: String(body.refusal || "") } : null;
        paint();
      });
    }

    function noteOf(button) {
      var row = button.closest(".vt-setaside-row");
      var field = row ? row.querySelector(".vt-setaside-note") : null;
      return field ? String(field.value) : "";
    }

    function send(button, leaf, body) {
      var label = button.getAttribute("data-chunk");
      var initials = String((ctx.initials && ctx.initials()) || "").trim().toUpperCase();
      if (!initials) { say(root, label, LINES.noInitials); return; }
      body.label = label;
      body.initials = initials;
      button.disabled = true;
      ctx.request(ctx.projectUrl(leaf), { method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" },
                                          body: JSON.stringify(body) }).then(function (answer) {
        if (ctx.guard && ctx.guard(answer)) return;
        if (answer.status === HTTP_OK) {
          var d = ctx.dossier() || {};
          var sentKey = String(d.job_id || "") + "|" + String(d.psx || "") + "|" + label;
          delete DRAFTS[sentKey];
          delete OPENED[sentKey];
          reload().then(function () { if (ctx.onChange) ctx.onChange(); });
          return;
        }
        var data = isObject(answer.body) ? answer.body : {};
        button.disabled = false;
        say(root, label, text(data.message) || text(data.error) || fill(LINES.failed, { status: answer.status }));
      });
    }

    if (!state.wired) {
      state.wired = true;
      root.addEventListener("input", function (event) {
        var field = event.target;
        if (!field || field.getAttribute("data-action") !== "note") return;
        DRAFTS[field.getAttribute("data-draft")] = String(field.value);
        var row = field.closest(".vt-setaside-row");
        var typed = !!String(field.value).trim();
        ["set-aside", "lift"].forEach(function (action) {
          var button = row ? row.querySelector('[data-action="' + action + '"]') : null;
          if (button && !(action === "set-aside" && state.read && !state.read.canSetAside)) button.disabled = !typed;
        });
      });
      root.addEventListener("click", function (event) {
        var button = event.target && event.target.closest ? event.target.closest("button[data-action]") : null;
        if (!button || button.disabled) return;
        var action = button.getAttribute("data-action");
        if (action === "set-aside-open" || action === "set-aside-cancel") {
          var d = ctx.dossier() || {};
          var label = button.getAttribute("data-chunk");
          var rowKey = String(d.job_id || "") + "|" + String(d.psx || "") + "|" + label;
          if (action === "set-aside-open") OPENED[rowKey] = true; else { delete OPENED[rowKey]; delete DRAFTS[rowKey]; }
          paint();
          var field = root.querySelector('.vt-setaside-note[data-chunk="' + String(label).replace(/["\\]/g, "\\$&") + '"]');
          if (field && field.focus) field.focus();
        } else if (action === "set-aside" || action === "lift") {
          var note = noteOf(button);
          if (!note.trim()) { say(root, button.getAttribute("data-chunk"), LINES.noNote); return; }
          send(button, action === "lift" ? "/set-aside/lift" : "/set-aside", { note: note });
        } else if (action === "flag-clear") {
          send(button, "/flag/clear", {});
        }
      });
    }

    state.reload = reload;
    root.innerHTML = '<p class="vt-review-dim">' + esc(LINES.loading) + "</p>";
    reload();
    return { reload: reload };
  }

  window.VoyagerToolsSetAside = Object.assign({ bind: bind }, helpers);
})();
