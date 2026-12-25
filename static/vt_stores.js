/* static/vt_stores.js - the Stores pane of the Atlas control panel, registered
 * on the pane seam of static/voyager_tools.js.
 *
 * The pane reads GET /api/stores (voyagertools/stores_pane.py): the store
 * settings, the driver's card for each shared folder and the finished list in
 * fill order with the place now receiving closings marked. Add place sends
 * POST /api/stores/place after a confirmation; each card's status button
 * sends POST /api/stores/place/status; Save the switch sends POST
 * /api/stores/switch. Every text from the server goes through esc() before
 * it reaches innerHTML.
 *
 * The pure helpers (esc, initialsSeed, addBody, cardHtml, finishedHtml,
 * switchLine, localLine) are exported to node through module.exports for
 * tests/test_stores_pane.py.
 */
(function () {
  "use strict";

  var INITIALS_RE = /^[A-Z]{2,4}$/;
  var RESERVE_RE = /^[0-9]{1,7}$/;
  var GB = 1e9;
  var SS_PANEL_INITIALS = "vt.initials";
  var SS_INITIALS = "vic_initials";
  var LINE_INITIALS = "Type your initials, two to four letters.";
  var LINE_RESERVE = "Type the reserve as a whole number of GB.";
  var LINE_SHARE = "Type the shared folder's name first.";
  var ROLE_WORDS = { working: "working copies", finished: "finished seasons", products: "products" };
  // What a batch on the new places does in each local place of places3d.json.
  var LOCAL_WORDS = { tear_processing: "builds and edits", tear_analysis: "analyses" };
  // The state roles of static/vicarius_roles.css: green verified, amber attention, red failed.
  var CHIP_ROLE = { green: "role-verified", amber: "role-attention", red: "role-failed" };
  // Each browser limit is the panel server's driver limit plus a margin (voyagertools/driver_client.py).
  var ADD_TIMEOUT_MS = 120000 + 60000 + 30000;

  /* ---- pure helpers (exported to node) ----------------------------------------- */

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  // initialsSeed(search, remembered): a valid initials parameter of the page
  // address, else the remembered value, else empty (decision 0010). Upper-cased.
  function initialsSeed(search, remembered) {
    var param = "";
    var match = /[?&]initials=([^&#]*)/.exec(String(search || ""));
    if (match) {
      try { param = decodeURIComponent(match[1].replace(/\+/g, " ")).trim().toUpperCase(); } catch (e) { param = ""; }
    }
    if (INITIALS_RE.test(param)) return param;
    var kept = String(remembered || "").trim().toUpperCase();
    return INITIALS_RE.test(kept) ? kept : "";
  }

  // addBody(share, reserve, role, initials): the body of POST /api/stores/place, or null when a field is wrong.
  function addBody(share, reserve, role, initials) {
    var s = String(share || "").trim();
    var r = String(reserve == null ? "" : reserve).trim().replace(/,/g, "");
    var who = String(initials || "").trim().toUpperCase();
    if (!s || !RESERVE_RE.test(r) || !INITIALS_RE.test(who) || !ROLE_WORDS[role]) return null;
    return { share: s, reserve_gb: parseInt(r, 10), role: role, initials: who, confirm: true };
  }

  function gigabytes(bytes) {
    return typeof bytes === "number" && isFinite(bytes) ? Math.round(bytes / GB).toLocaleString("en-US") + " GB" : "unread";
  }

  // cardHtml(report, place, reading): one card: chip, share, roles, room and the transects that fit.
  function cardHtml(report, place, reading) {
    var r = report || {};
    var p = place || {};
    var rd = reading || {};
    var chip = CHIP_ROLE[r.chip] || "role-failed";
    var roles = (r.roles || p.roles || []).map(function (x) { return ROLE_WORDS[x] || String(x); }).join(", ");
    var fits = typeof r.transects_fit === "number" ? "fits " + r.transects_fit + " transect" + (r.transects_fit === 1 ? "" : "s") : "room unknown";
    var meta = [roles || "no role", "free " + gigabytes(r.free_bytes != null ? r.free_bytes : rd.free_bytes),
                "reserve " + gigabytes(r.reserve_bytes), fits];
    if (rd.write_test) meta.push("write test " + rd.write_test);
    if (rd.stale) meta.push("reading from " + rd.read_at);
    if (p.status === "read_only") meta.push("read only");
    var name = esc(r.share || p.share || r.place || p.name);
    var html = '<li class="row"><span class="row-name"><span class="vt-state"><span class="chip ' + chip +
      '" aria-hidden="true"></span>' + name + "</span></span>" +
      '<span class="row-meta">' + meta.map(esc).join(" &middot; ") + "</span>";
    if (r.sentence) html += '<span class="row-meta">' + esc(r.sentence) + "</span>";
    if (p.name) {
      var to = p.status === "read_only" ? "active" : "read_only";
      var label = to === "active" ? "Set active" : "Set read only";
      var tip = to === "active" ? "Let VICARIUS write to this place again, after a confirmation."
        : "Stop every new write to this place, after a confirmation. VICARIUS keeps reading what it holds and never removes the place.";
      html += '<span class="row-act"><button type="button" class="btn btn-mini" data-st-status="' + esc(to) +
        '" data-st-place="' + esc(p.name) + '" title="' + esc(tip) + '">' + esc(label) + "</button></span>";
    }
    return html + "</li>";
  }

  // finishedHtml(rows): the finished list in fill order, the receiving place marked.
  function finishedHtml(rows) {
    return (rows || []).map(function (row) {
      var mark = row.receiving ? " &middot; receives closings now" : "";
      var state = row.status === "read_only" ? " &middot; read only" : "";
      return '<li class="row"><span class="row-name">' + esc(row.position) + ". " + esc(row.share) + "</span>" +
        '<span class="row-meta">' + esc(row.root) + state + mark + "</span></li>";
    }).join("");
  }

  // switchLine(version): the sentence under New batches.
  function switchLine(version) {
    return version === 2 ? "New batches use the new places." : "New batches use the old places.";
  }

  // localLine(local): the sentence naming the folders on this machine a batch on the new places
  // works in (GET /api/stores "local", from places3d.json); "" when the settings list none. The
  // pane writes it with textContent, so it is plain text.
  function localLine(local) {
    var parts = (Array.isArray(local) ? local : []).filter(function (p) { return p && p.root; }).map(function (p) {
      var words = LOCAL_WORDS[p.name];
      return words ? words + " in " + String(p.root) : String(p.name || "") + " in " + String(p.root);
    });
    if (!parts.length) return "";
    var tail = parts.length > 1 ? parts.slice(0, -1).join(", ") + " and " + parts[parts.length - 1] : parts[0];
    return "On this machine, a batch on the new places " + tail + ".";
  }

  var helpers = { esc: esc, initialsSeed: initialsSeed, addBody: addBody, cardHtml: cardHtml, finishedHtml: finishedHtml,
                  switchLine: switchLine, localLine: localLine, INITIALS_RE: INITIALS_RE };
  if (typeof module === "object" && module && module.exports) module.exports = helpers;
  if (typeof window === "undefined") return;

  /* ---- the pane ------------------------------------------------------------------ */

  function register(key, init) {
    var vt = window.VoyagerTools = window.VoyagerTools || {};
    if (typeof vt.registerPane === "function") vt.registerPane(key, init);
    else (vt._pendingPanes = vt._pendingPanes || []).push([key, init]);
  }

  register("stores", function (ctx) {
    var el = {
      settingsError: ctx.q("st-settings-error"), switchLine: ctx.q("st-switch-line"), localLine: ctx.q("st-local-line"), sw: ctx.q("st-switch"),
      swGo: ctx.q("st-switch-go"), cardsError: ctx.q("st-cards-error"), cards: ctx.q("st-cards"),
      finishedLine: ctx.q("st-finished-line"), finished: ctx.q("st-finished"), share: ctx.q("st-share"),
      reserve: ctx.q("st-reserve"), role: ctx.q("st-role"), initials: ctx.q("st-initials"), addGo: ctx.q("st-add-go"),
      refresh: ctx.q("st-refresh"), result: ctx.q("st-result")
    };
    var st = { version: 1 };

    function remembered() {
      var box = ctx.root.querySelector("#vt-initials");
      var kept = "";
      try { kept = window.sessionStorage.getItem(SS_PANEL_INITIALS) || window.sessionStorage.getItem(SS_INITIALS) || ""; } catch (e) { kept = ""; }
      return (box && box.value) || kept;
    }
    function signer() {
      var v = String(el.initials.value || "").trim().toUpperCase();
      return INITIALS_RE.test(v) ? v : initialsSeed(window.location.search, remembered());
    }
    el.initials.addEventListener("input", function () { el.initials.value = el.initials.value.toUpperCase(); });

    function show(node, text) {
      node.textContent = text || "";
      node.hidden = !text;
    }

    function draw(data) {
      show(el.settingsError, data.settings_error);
      show(el.cardsError, data.cards_error);
      var settings = data.settings || {};
      st.version = settings.layout_version_for_new_batches === 2 ? 2 : 1;
      el.sw.checked = st.version === 2;
      el.switchLine.textContent = data.settings_error ? "" : switchLine(st.version);
      el.localLine.textContent = data.settings_error ? "" : localLine(data.local);
      el.localLine.hidden = !el.localLine.textContent;
      var places = {};
      (data.places || []).forEach(function (p) { places[p.name] = p; });
      var readings = {};
      (data.cards || []).forEach(function (r) { readings[r.place] = r; });
      var shown = {};
      var html = (data.reports || []).map(function (r) { shown[r.place] = true; return cardHtml(r, places[r.place], readings[r.place]); });
      (data.places || []).forEach(function (p) { if (!shown[p.name]) html.push(cardHtml({ roles: p.roles }, p, readings[p.name])); });
      el.cards.innerHTML = html.join("");
      el.finishedLine.textContent = data.finished_line || "";
      el.finished.innerHTML = finishedHtml(data.finished);
    }

    function load() {
      if (!el.initials.value) el.initials.value = initialsSeed(window.location.search, remembered());
      return ctx.api("/api/stores").then(function (res) {
        if (ctx.isRelocked()) return;
        if (!res.ok) { ctx.fail(el.result, res); return; }
        draw(res.data || {});
      });
    }

    function post(path, body, okLines, timeoutMs) {
      ctx.setResult(el.result, "");
      return ctx.api(path, { method: "POST", body: body, timeoutMs: timeoutMs }).then(function (res) {
        if (!res.ok) { ctx.fail(el.result, res); return; }
        var data = res.data || {};
        var lines = [data.line].concat(okLines || []).concat(data.driver_line ? [data.driver_line] : []).filter(Boolean);
        ctx.setResult(el.result, esc(lines.join(" ")), data.driver_line ? "warn" : "");
        return load();
      });
    }

    el.addGo.addEventListener("click", function () {
      if (!String(el.share.value || "").trim()) { ctx.setResult(el.result, esc(LINE_SHARE), "error"); el.share.focus(); return; }
      var body = addBody(el.share.value, el.reserve.value, el.role.value, signer());
      if (!body) {
        var line = RESERVE_RE.test(String(el.reserve.value || "").trim().replace(/,/g, "")) ? LINE_INITIALS : LINE_RESERVE;
        ctx.setResult(el.result, esc(line), "error");
        return;
      }
      ctx.confirmDialog({ title: "Add " + body.share, okLabel: "Add place",
                          lines: ["VICARIUS finds " + body.share + " on the storage server, runs the write test there, and adds it to the end of the " +
                                  ROLE_WORDS[body.role] + " list with a reserve of " + body.reserve_gb.toLocaleString("en-US") + " GB.",
                                  "Nothing is saved when the test fails."] }).then(function (ok) {
        if (ok) post("/api/stores/place", body, [], ADD_TIMEOUT_MS);
      });
    });

    el.cards.addEventListener("click", function (e) {
      var btn = e.target.closest ? e.target.closest("button[data-st-status]") : null;
      if (!btn) return;
      var who = signer();
      if (!who) { ctx.setResult(el.result, esc(LINE_INITIALS), "error"); el.initials.focus(); return; }
      var place = btn.getAttribute("data-st-place");
      var status = btn.getAttribute("data-st-status");
      ctx.confirmDialog({ title: (status === "active" ? "Set " : "Stop writes to ") + place, okLabel: "Save",
                          lines: [status === "active" ? "VICARIUS may write to " + place + " again." :
                                  "VICARIUS writes nothing new to " + place + " and keeps reading what it holds."] }).then(function (ok) {
        if (ok) post("/api/stores/place/status", { place: place, status: status, initials: who, confirm: true });
      });
    });

    el.swGo.addEventListener("click", function () {
      var who = ctx.initials(el.result);
      if (!who) return;
      var version = el.sw.checked ? 2 : 1;
      ctx.confirmDialog({ title: version === 2 ? "New batches on the new places" : "New batches on the old places", okLabel: "Save",
                          lines: [switchLine(version), "Batches already made keep the places their records name."] }).then(function (ok) {
        if (ok) post("/api/stores/switch", { layout_version: version, initials: who, confirm: true });
        else el.sw.checked = st.version === 2;
      });
    });

    el.refresh.addEventListener("click", function () { load(); });
    return load;
  });
})();
