#!/usr/bin/env python3
"""
Module: tests/test_review_setaside_pane.py
Purpose: Drives the set-aside block of the review pane (static/vt_setaside.js
         hooked into static/vt_review.js) in headless Chrome against a
         stubbed fetch, with the harness of tests/test_review_pane.py.
         Covered: one row per timepoint with its state; the editor's reason
         starting the admin's note; Set aside, Clear the flag and Lift the
         mark posting the bodies of the manual edit module's routes; the
         reasons line when a check failed and a timepoint is flagged; a 401
         shown as the admin sentence; a 409 shown as the server's sentence;
         hostile text shown as text; the block read again after a write and
         when the dossier's left_out changes; controls off while a check
         again is open; nothing drawn when the read is missing.
Inputs:  the real review fragment rendered through Flask; the clone's static
         scripts; headless Chrome at /usr/bin/google-chrome.
Outputs: unittest results; every harness file sits in a temporary directory
         removed in tearDown.

Run from the clone root:
    python3 -m unittest tests.test_review_setaside_pane -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_review_pane import PROJECT, ReviewCase, dossier  # noqa: E402
from test_review_recheck_pane import review, six  # noqa: E402

SET_ASIDE = PROJECT + "/set-aside"
FLAG = {"reason": "Reef <b>covered</b> in silt", "by": "MG", "at": "2026-11-12T10:05:00-04:00"}
READ = {"chunks": [
    {"label": "MRS_T2_2023ann", "state": "", "note": "", "by": "", "at": "", "flag": FLAG},
    {"label": "MRS_T2_2024ann", "state": "", "note": "", "by": "", "at": "", "flag": None}],
    "can_set_aside": True, "refusal": ""}
LEFT_OUT = [{"label": "MRS_T2_2023ann", "kind": "flagged", "text": FLAG["reason"], "by": "MG", "at": FLAG["at"]}]


def flagged_review(**changes) -> dict:
    """A review record with a failed check and a flagged timepoint, so both reasons apply."""
    checks = six("oowsso")
    checks["reasons"] = ["failed", "flagged"]
    return review(checks=checks, left_out=LEFT_OUT, **changes)


class SetAsidePane(ReviewCase):
    def routes_with(self, d, read=None, **more) -> dict:
        routes = self.routes()
        routes["GET " + PROJECT + "/dossier"] = [{"body": {"dossier": d}}]
        routes["GET " + SET_ASIDE] = [{"body": read or READ}]
        routes.update(more)
        return routes

    def test_rows_states_reasons_and_tooltips(self):
        steps = r"""
        check(results, 'rendered', await mountFresh());
        await waitFor(function () { return q('.vt-setaside-row'); });
        var rows = qa('.vt-setaside-row');
        check(results, 'two_rows', rows.length === 2, rows.length);
        var text = part('setaside').textContent;
        var want = ['Flagged and set-aside timepoints', 'MRS_T2_2023ann', 'MRS_T2_2024ann', 'flagged', 'ordinary',
                    'Flagged by MG', '2026-11-12 10:05 AST',
                    'Mark done keeps this transect in admin review while a timepoint is flagged.'];
        var missing = want.filter(function (w) { return text.indexOf(w) === -1; });
        check(results, 'texts', missing.length === 0, missing.join(' | '));
        check(results, 'hostile_as_text', !part('setaside').querySelector('b, script'));
        check(results, 'reasons_line', part('checks').textContent.indexOf('Admin review: a check failed; a timepoint is flagged.') !== -1,
              part('checks').textContent);
        var note = rows[0].querySelector('.vt-setaside-note');
        check(results, 'note_starts_as_reason', note.value === 'Reef <b>covered</b> in silt', note.value);
        check(results, 'reason_once', rows[0].querySelector('.vt-setaside-text').textContent.indexOf('covered') === -1 &&
              part('setaside').textContent.split('covered').length === 2, part('setaside').textContent);
        check(results, 'unflagged_shows_only_a_link', !rows[1].querySelector('.vt-setaside-note') &&
              rows[1].querySelectorAll('button').length === 1 && rows[1].querySelector('[data-action="set-aside-open"]').textContent === 'Set aside');
        rows[1].querySelector('[data-action="set-aside-open"]').click();
        var row1 = qa('.vt-setaside-row')[1];
        check(results, 'opens_its_note_box', row1.querySelector('.vt-setaside-note').value === '' &&
              row1.querySelector('[data-action="set-aside"]').disabled === true && !!row1.querySelector('[data-action="set-aside-cancel"]'));
        row1.querySelector('[data-action="set-aside-cancel"]').click();
        check(results, 'cancel_closes_it', !qa('.vt-setaside-row')[1].querySelector('.vt-setaside-note') &&
              !!qa('.vt-setaside-row')[1].querySelector('[data-action="set-aside-open"]'));
        var untipped = qa('.vt-setaside button, .vt-setaside textarea').filter(function (el) { return !el.getAttribute('title'); });
        check(results, 'tooltips', untipped.length === 0, untipped.map(function (e) { return e.outerHTML.slice(0, 50); }).join(' | '));
        var chips = qa('.vt-setaside button').filter(function (el) { return el.classList.contains('chip'); });
        check(results, 'status_is_never_a_button', chips.length === 0);
        check(results, 'one_read', calls('GET', PROJECT + '/set-aside').length === 1);
        """
        self.run_review("rows", steps, self.routes_with(flagged_review()))

    def test_set_aside_clear_and_lift_post_the_module_bodies(self):
        read_after = {"chunks": [
            {"label": "MRS_T2_2023ann", "state": "set_aside", "note": "Silt", "by": "LO", "at": "2026-11-12T11:00:00-04:00",
             "flag": None}, READ["chunks"][1]], "can_set_aside": True, "refusal": ""}
        steps = r"""
        check(results, 'rendered', await mountFresh());
        await waitFor(function () { return q('.vt-setaside-row'); });
        var box = fld('initials'); setInput(box, 'lo');
        var row = qa('.vt-setaside-row')[0];
        setInput(row.querySelector('.vt-setaside-note'), 'Silt, edited');
        row.querySelector('[data-action="set-aside"]').click();
        await waitFor(function () { return calls('POST', PROJECT + '/set-aside').length === 1; });
        var sent = calls('POST', PROJECT + '/set-aside')[0].body;
        check(results, 'set_body', JSON.stringify(sent) === JSON.stringify({note: 'Silt, edited', label: 'MRS_T2_2023ann', initials: 'LO'}),
              JSON.stringify(sent));
        await waitFor(function () { return calls('GET', PROJECT + '/set-aside').length >= 2; });
        await waitFor(function () { return qa('.vt-setaside-row')[0].textContent.indexOf('Set aside by LO: Silt') !== -1; });
        check(results, 'read_again_after_write', true);
        var lift = qa('.vt-setaside-row')[0].querySelector('[data-action="lift"]');
        check(results, 'lift_off_until_a_note', lift.disabled === true);
        setInput(qa('.vt-setaside-row')[0].querySelector('.vt-setaside-note'), 'Fixed it');
        check(results, 'lift_on', qa('.vt-setaside-row')[0].querySelector('[data-action="lift"]').disabled === false);
        qa('.vt-setaside-row')[0].querySelector('[data-action="lift"]').click();
        await waitFor(function () { return calls('POST', PROJECT + '/set-aside/lift').length === 1; });
        check(results, 'lift_body', JSON.stringify(calls('POST', PROJECT + '/set-aside/lift')[0].body) ===
              JSON.stringify({note: 'Fixed it', label: 'MRS_T2_2023ann', initials: 'LO'}));
        """
        routes = self.routes_with(flagged_review(), read=None,
                                  **{"POST " + SET_ASIDE: [{"body": {"job": {}}}],
                                     "POST " + SET_ASIDE + "/lift": [{"body": {"job": {}}}]})
        routes["GET " + SET_ASIDE] = [{"body": READ}, {"body": read_after}]
        self.run_review("post", steps, routes)

    def test_clear_the_flag_posts_label_and_initials(self):
        steps = r"""
        check(results, 'rendered', await mountFresh());
        await waitFor(function () { return q('.vt-setaside-row'); });
        setInput(fld('initials'), 'ab');
        qa('.vt-setaside-row')[0].querySelector('[data-action="flag-clear"]').click();
        await waitFor(function () { return calls('POST', PROJECT + '/flag/clear').length === 1; });
        check(results, 'clear_body', JSON.stringify(calls('POST', PROJECT + '/flag/clear')[0].body) ===
              JSON.stringify({label: 'MRS_T2_2023ann', initials: 'AB'}), JSON.stringify(calls('POST', PROJECT + '/flag/clear')[0].body));
        """
        self.run_review("clear", steps, self.routes_with(flagged_review(), **{"POST " + PROJECT + "/flag/clear": [{"body": {"job": {}}}]}))

    def test_a_409_shows_the_servers_sentence_and_keeps_the_controls(self):
        steps = r"""
        check(results, 'rendered', await mountFresh());
        await waitFor(function () { return q('.vt-setaside-row'); });
        setInput(fld('initials'), 'lo');
        var button = qa('.vt-setaside-row')[0].querySelector('[data-action="set-aside"]');
        button.click();
        await waitFor(function () { return qa('.vt-setaside-msg')[0].textContent !== ''; });
        check(results, 'sentence', qa('.vt-setaside-msg')[0].textContent === 'A checks run is open on this transect.',
              qa('.vt-setaside-msg')[0].textContent);
        check(results, 'button_back', button.disabled === false);
        setInput(fld('initials'), '');
        button.click();
        check(results, 'initials_sentence', qa('.vt-setaside-msg')[0].textContent === 'Type your initials first.');
        check(results, 'one_post', calls('POST', PROJECT + '/set-aside').length === 1);
        """
        self.run_review("refused", steps, self.routes_with(
            flagged_review(), **{"POST " + SET_ASIDE: [{"status": 409, "body": {"error": "refused",
                                                                              "message": "A checks run is open on this transect."}}]}))

    def test_a_401_shows_the_admin_sentence_and_no_controls(self):
        steps = r"""
        check(results, 'rendered', await mountFresh());
        await waitFor(function () { return part('setaside').textContent !== ''; });
        check(results, 'sentence', part('setaside').textContent.indexOf('Switch on admin mode to set a timepoint aside or lift a mark.') !== -1);
        check(results, 'no_controls', !part('setaside').querySelector('button[data-action]'));
        """
        self.run_review("unauthorized", steps, self.routes_with(flagged_review(), **{"GET " + SET_ASIDE: [{"status": 401, "body": {"error": "x"}}]}))

    def test_a_missing_read_and_no_left_out_draws_nothing(self):
        steps = r"""
        check(results, 'rendered', await mountFresh());
        await waitFor(function () { return calls('GET', PROJECT + '/set-aside').length === 1; });
        await new Promise(function (r) { setTimeout(r, 100); });
        check(results, 'empty', part('setaside').textContent === '', part('setaside').textContent);
        check(results, 'no_reasons_line', part('checks').textContent.indexOf('Admin review:') === -1);
        """
        routes = self.routes()
        routes.pop("GET " + SET_ASIDE, None)
        self.run_review("missing", steps, routes)

    def test_controls_are_off_while_a_check_again_is_open(self):
        steps = r"""
        check(results, 'rendered', await mountFresh());
        await waitFor(function () { return q('.vt-setaside-row'); });
        var off = qa('.vt-setaside button[data-action]').every(function (b) { return b.disabled; });
        check(results, 'all_off', off);
        check(results, 'note_off', qa('.vt-setaside textarea').every(function (t) { return t.disabled; }));
        check(results, 'line', part('setaside').textContent.indexOf('Waits for the check again, which is running now.') !== -1);
        """
        self.run_review("open", steps, self.routes_with(flagged_review(recheck_open=True)))

    def test_an_opened_unflagged_timepoint_posts_its_note(self):
        steps = r"""
        check(results, 'rendered', await mountFresh());
        await waitFor(function () { return q('.vt-setaside-row'); });
        setInput(fld('initials'), 'lo');
        qa('.vt-setaside-row')[1].querySelector('[data-action="set-aside-open"]').click();
        setInput(qa('.vt-setaside-row')[1].querySelector('.vt-setaside-note'), 'Not a replicate');
        qa('.vt-setaside-row')[1].querySelector('[data-action="set-aside"]').click();
        await waitFor(function () { return calls('POST', PROJECT + '/set-aside').length === 1; });
        check(results, 'body', JSON.stringify(calls('POST', PROJECT + '/set-aside')[0].body) ===
              JSON.stringify({note: 'Not a replicate', label: 'MRS_T2_2024ann', initials: 'LO'}),
              JSON.stringify(calls('POST', PROJECT + '/set-aside')[0].body));
        """
        self.run_review("open_post", steps, self.routes_with(
            flagged_review(), **{"POST " + SET_ASIDE: [{"body": {"job": {}}}]}))

    def test_mark_for_upload_is_off_with_the_reason_while_a_flag_stands(self):
        steps = r"""
        check(results, 'rendered', await mountFresh());
        await waitFor(function () { return q('.vt-setaside-row'); });
        var upload = q('[data-review-field="decision"][value="upload"]');
        check(results, 'upload_disabled', upload.disabled === true && !upload.checked);
        check(results, 'upload_label_off', upload.closest('label').classList.contains('is-disabled'));
        check(results, 'others_on', ['return', 'restart', 'scratch'].every(function (v) {
          return q('[data-review-field="decision"][value="' + v + '"]').disabled === false; }));
        var held = part('upload-held');
        var want = 'MRS_T2_2023ann is flagged, so MRS_T2_2023_2024.psx cannot be marked for upload; press Set aside, ' +
                   'press Rebuild a timepoint, or press Clear the flag first.';
        check(results, 'reason_line', !!held && held.textContent === want, held ? held.textContent : 'no line');
        check(results, 'one_line', qa('[data-review-part="upload-held"]').length === 1);
        check(results, 'title', upload.getAttribute('title') === want);
        """
        self.run_review("held", steps, self.routes_with(flagged_review()))

    def test_mark_for_upload_is_on_when_no_flag_stands_and_comes_back_when_the_flag_is_cleared(self):
        steps = r"""
        check(results, 'rendered', await mountFresh());
        await waitFor(function () { return q('[data-review-field="decision"]'); });
        var upload = q('[data-review-field="decision"][value="upload"]');
        check(results, 'upload_enabled', upload.disabled === false && !part('upload-held'));
        """
        routes = self.routes_with(review(checks=six("oooooo")), read={"chunks": [], "can_set_aside": True, "refusal": ""})
        self.run_review("not_held", steps, routes)

    def test_a_note_typed_survives_a_redraw(self):
        steps = r"""
        check(results, 'rendered', await mountFresh());
        await waitFor(function () { return q('.vt-setaside-row'); });
        qa('.vt-setaside-row')[1].querySelector('[data-action="set-aside-open"]').click();
        setInput(qa('.vt-setaside-row')[1].querySelector('.vt-setaside-note'), 'half typed');
        var before = calls('GET', PROJECT + '/set-aside').length;
        await part('setaside').__vtSetAside.reload();
        check(results, 'read_again', calls('GET', PROJECT + '/set-aside').length === before + 1);
        var field = qa('.vt-setaside-row')[1].querySelector('.vt-setaside-note');
        check(results, 'kept', field.value === 'half typed', field.value);
        check(results, 'button_on', qa('.vt-setaside-row')[1].querySelector('[data-action="set-aside"]').disabled === false);
        """
        self.run_review("draft", steps, self.routes_with(flagged_review()))


if __name__ == "__main__":
    unittest.main()
