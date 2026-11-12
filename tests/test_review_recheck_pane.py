#!/usr/bin/env python3
"""
Module: tests/test_review_recheck_pane.py
Purpose: Drives the recheck controls of the review pane (static/vt_review.js,
         decision D8 of the 2026-11-12 manual edit admin recheck plan) in
         headless Chrome against a stubbed fetch and a stubbed window.open,
         with the harness of tests/test_review_pane.py. Covered: Mark done
         and Open the walkthrough offered only when the record allows a
         recheck, Mark done posting .../done with the pane's initials and
         opening the checks window by the manual edit module's name and size,
         a 409 shown as the server's sentence with no window, the button
         reading Open the checks window while a recheck is open, initials and
         pop-up refusals on the pane's line, an open walkthrough reused, the
         five second re-read that redraws the lights, the state badge and the
         decision form without wiping typed text, the pane's old view of a
         transect that left review, and the poll stopping at an unmount, at a
         transect leaving review and after thirty minutes.
Inputs:  the real review fragment rendered through Flask; the clone's static
         scripts; headless Chrome at /usr/bin/google-chrome.
Outputs: unittest results; every harness file sits in a temporary directory
         removed in tearDown.

Run from the clone root:
    python3 -m unittest tests.test_review_recheck_pane -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_review_pane import JOB, PROJECT, PSX, ReviewCase, dossier, js  # noqa: E402

RULES = ["chunks", "transform", "faces", "scale", "align", "steps"]
CHECKS_NAME = "manual-edit-checks-" + JOB + "-" + PSX.replace(".psx", "")
WALK_NAME = "manual-edit-walkthrough-" + JOB
WINDOW_STUB = r"""
window.__OPENED__ = [];
window.__HANDLES__ = {};
window.__BLOCK__ = false;
window.open = function (url, name, features) {
  window.__OPENED__.push({ url: url, name: name, features: features });
  if (window.__BLOCK__) return null;
  var h = window.__HANDLES__[name];
  if (!h) {
    h = { name: name, hrefs: [], focused: 0, store: {}, location: { pathname: '', search: '', set href(v) { h.hrefs.push(v); } },
          sessionStorage: { setItem: function (k, v) { h.store[k] = v; } }, focus: function () { h.focused += 1; } };
    window.__HANDLES__[name] = h;
  }
  return h;
};
"""


def six(levels: str, fixed: bool = False) -> dict:
    """A checks record with the six checks at the given levels, one letter each: o ok, w warn, s stop."""
    word = {"o": "ok", "w": "warn", "s": "stop"}
    items = [{"level": word[ch], "rule": rule, "line": f"line {rule}", "fixed": fixed}
             for ch, rule in zip(levels, RULES)]
    return {"at": "2026-11-12T16:00:00-04:00", "by": "AB", "verdict": "stop", "outcome": "review", "items": items}


def review(**changes) -> dict:
    """A review record with the six checks as lights and the recheck keys; keys in changes replace."""
    base = dossier(checks=six("oowsso"), can_recheck=True, recheck_open=False)
    base.update(changes)
    return base


class RecheckCase(ReviewCase):
    def run_recheck(self, name: str, steps: str, dossiers: list, budget_ms: int = 60000) -> dict:
        routes = self.routes()
        routes["GET " + PROJECT + "/dossier"] = [{"body": {"dossier": d}} for d in dossiers]
        routes["POST " + PROJECT + "/done"] = [{"status": 202, "body": {"job": {}, "run_id": "R1"}}]
        head_extra = WINDOW_STUB
        from test_review_pane import REVIEW_PRELUDE, SESSION_STUB  # noqa: E402
        import json
        head = (SESSION_STUB + head_extra + "window.__FRAGMENT__ = " + js(self.fragment) + ";"
                + "window.__ROUTES__ = " + js(routes) + ";"
                + f"var JOB = {json.dumps(JOB)}; var PSX = {json.dumps(PSX)}; var PROJECT = {json.dumps(PROJECT)};"
                + f"var CHECKS_NAME = {json.dumps(CHECKS_NAME)}; var WALK_NAME = {json.dumps(WALK_NAME)};")
        return self.run_steps(name, REVIEW_PRELUDE + steps, None, head_js=head, budget_ms=budget_ms)


class Buttons(RecheckCase):
    def test_offered_when_the_record_allows_and_missing_key_counts_as_true(self):
        no_key = review()
        del no_key["can_recheck"]
        del no_key["recheck_open"]
        steps = r"""
        await mountFresh();
        check(results, 'both', act('mark-done') && act('walkthrough'));
        check(results, 'labels', act('mark-done').textContent === 'Mark done' && act('walkthrough').textContent === 'Open the walkthrough');
        check(results, 'beside_open', act('open').parentNode === act('mark-done').closest('.vt-review-open'));
        check(results, 'tips', act('mark-done').title.length > 30 && act('walkthrough').title.length > 30);
        check(results, 'six_lights', qa('.vt-review-check').length === 6, String(qa('.vt-review-check').length));
        var chips = qa('.vt-review-check-head .chip').map(function (c) { return c.className.replace('chip ', ''); });
        check(results, 'chips_by_level', JSON.stringify(chips) === JSON.stringify(['check-passed', 'check-passed', 'role-attention', 'role-failed', 'role-failed', 'check-passed']), JSON.stringify(chips));
        await mountFresh();
        """
        self.run_recheck("rc_offered", steps, [review()])
        steps2 = steps.split("check(results, 'six_lights'")[0] + "\n"
        self.run_recheck("rc_no_key", steps2, [no_key])

    def test_not_offered_when_the_record_forbids_or_the_state_is_not_review(self):
        steps = r"""
        await mountFresh();
        check(results, 'forbidden_none', !act('mark-done') && !act('walkthrough'));
        check(results, 'open_stays', !!act('open'));
        setDossier([{ body: { dossier: __UP__ } }]);
        await mountFresh();
        check(results, 'upload_none', !act('mark-done') && !act('walkthrough'));
        """.replace("__UP__", js(review(state="upload", decisions=[], can_return_to_review=True)))
        self.run_recheck("rc_not_offered", steps, [review(can_recheck=False)])

    def test_the_label_follows_recheck_open(self):
        steps = r"""
        await mountFresh();
        check(results, 'label', act('mark-done').textContent === 'Open the checks window', act('mark-done').textContent);
        check(results, 'tip_differs', /^Press to open the checks window/.test(act('mark-done').title), act('mark-done').title);
        """
        self.run_recheck("rc_label", steps, [review(recheck_open=True)])


class MarkDone(RecheckCase):
    def test_posts_done_with_the_initials_and_opens_the_checks_window(self):
        steps = r"""
        await mountFresh();
        setInput(fld('initials'), 'ab');
        act('mark-done').click(); act('mark-done').click();
        check(results, 'opened', await waitFor(function () { return window.__OPENED__.length === 1; }), part('open-line').textContent);
        var p = posts('/done');
        check(results, 'one_post', p.length === 1, String(p.length));
        check(results, 'body', p[0] && JSON.stringify(p[0].body) === '{"initials":"AB"}', JSON.stringify(p[0] && p[0].body));
        var o = window.__OPENED__[0];
        check(results, 'name', o.name === CHECKS_NAME, o.name);
        check(results, 'size', /width=560,/.test(o.features) && /top=0/.test(o.features) && /height=\d+/.test(o.features), o.features);
        var h = window.__HANDLES__[CHECKS_NAME];
        check(results, 'address', h.hrefs.length === 1 && h.hrefs[0] === '/popout/manual-edit-checks?job=' + JOB + '&psx=' + PSX, JSON.stringify(h.hrefs));
        check(results, 'no_second_start', h.hrefs[0].indexOf('start=') === -1);
        check(results, 'initials_handed_on', h.store['manualEdit.initials'] === 'AB', JSON.stringify(h.store));
        check(results, 'focused', h.focused === 1);
        check(results, 'line', part('open-line').textContent === 'The checks of ' + PSX + ' run in their own window.', part('open-line').textContent);
        check(results, 'remembered', sessionStorage.getItem('vt.initials') === 'AB');
        """
        open_after = review(recheck_open=True)
        self.run_recheck("rc_mark_done", steps, [review(), open_after])

    def test_a_409_shows_the_servers_sentence_and_opens_nothing(self):
        steps = r"""
        window.__ROUTES__['POST ' + PROJECT + '/done'] = [{ status: 409, body: { error: 'Align chunks is running on SVN_T2_2023_2025.psx; wait for it to finish.' } }];
        await mountFresh();
        act('mark-done').click();
        check(results, 'sentence', await waitFor(function () { return part('open-line').textContent.indexOf('Align chunks is running') === 0; }), part('open-line').textContent);
        check(results, 'error_colour', part('open-line').classList.contains('is-error'));
        check(results, 'no_window', window.__OPENED__.length === 0);
        check(results, 'button_back', act('mark-done').disabled === false);
        """
        self.run_recheck("rc_409", steps, [review()])

    def test_while_a_recheck_is_open_the_button_only_opens_the_window(self):
        steps = r"""
        await mountFresh();
        act('mark-done').click();
        check(results, 'opened', await waitFor(function () { return window.__OPENED__.length === 1; }));
        check(results, 'no_post', posts('/done').length === 0);
        var h = window.__HANDLES__[CHECKS_NAME];
        check(results, 'address', h.hrefs[0] === '/popout/manual-edit-checks?job=' + JOB + '&psx=' + PSX);
        check(results, 'name', window.__OPENED__[0].name === CHECKS_NAME);
        """
        self.run_recheck("rc_open_only", steps, [review(recheck_open=True)])

    def test_an_open_checks_window_already_on_the_transect_is_not_reloaded(self):
        steps = r"""
        await mountFresh();
        var h = { name: CHECKS_NAME, hrefs: [], focused: 0, store: {}, sessionStorage: { setItem: function () {} },
                  location: { pathname: '/popout/manual-edit-checks', search: '?job=' + JOB + '&psx=' + PSX },
                  focus: function () { this.focused += 1; } };
        window.__HANDLES__[CHECKS_NAME] = h;
        act('mark-done').click();
        check(results, 'focused_only', await waitFor(function () { return h.focused === 1; }) && h.hrefs.length === 0);
        """
        self.run_recheck("rc_reuse_checks", steps, [review(recheck_open=True)])

    def test_bad_initials_and_a_blocked_popup_say_so_on_the_line(self):
        steps = r"""
        await mountFresh();
        setInput(fld('initials'), 'L0');
        act('mark-done').click();
        check(results, 'initials_line', part('open-line').textContent === 'Type your initials, two to four letters, for example LO.', part('open-line').textContent);
        check(results, 'nothing_posted', posts('/done').length === 0 && window.__OPENED__.length === 0);
        check(results, 'focused', document.activeElement === fld('initials'));
        setInput(fld('initials'), 'LO');
        window.__BLOCK__ = true;
        act('mark-done').click();
        check(results, 'blocked', await waitFor(function () { return /blocked the checks window/.test(part('open-line').textContent); }), part('open-line').textContent);
        check(results, 'posted_once', posts('/done').length === 1);
        check(results, 'error_colour', part('open-line').classList.contains('is-error'));
        """
        self.run_recheck("rc_refusals", steps, [review(), review(recheck_open=True)])

    def test_a_locked_answer_shows_the_relock_line(self):
        steps = r"""
        window.__ROUTES__['POST ' + PROJECT + '/done'] = [{ status: 401, body: { error: 'locked', need_unlock: true } }];
        await mountFresh();
        act('mark-done').click();
        check(results, 'relock', await waitFor(function () { return act('unlock'); }), host.textContent);
        check(results, 'no_window', window.__OPENED__.length === 0);
        """
        self.run_recheck("rc_locked", steps, [review()])


class Walkthrough(RecheckCase):
    def test_opens_the_walkthrough_of_the_job_on_the_transect(self):
        steps = r"""
        await mountFresh();
        act('walkthrough').click();
        check(results, 'opened', await waitFor(function () { return window.__OPENED__.length === 1; }));
        var o = window.__OPENED__[0];
        check(results, 'name', o.name === WALK_NAME, o.name);
        check(results, 'size', /width=440,/.test(o.features) && /top=0/.test(o.features), o.features);
        var h = window.__HANDLES__[WALK_NAME];
        check(results, 'address', h.hrefs.length === 1 && h.hrefs[0] === '/popout/manual-edit?job=' + JOB + '&psx=' + PSX, JSON.stringify(h.hrefs));
        check(results, 'no_post', calls('POST', PROJECT).length === 0);
        """
        self.run_recheck("rc_walk", steps, [review()])

    def test_an_open_walkthrough_on_the_same_transect_is_only_focused(self):
        steps = r"""
        await mountFresh();
        var h = { name: WALK_NAME, hrefs: [], focused: 0, sessionStorage: { setItem: function () {} },
                  location: { pathname: '/popout/manual-edit', search: '?job=' + JOB + '&psx=' + PSX },
                  focus: function () { this.focused += 1; } };
        window.__HANDLES__[WALK_NAME] = h;
        act('walkthrough').click();
        check(results, 'focused_only', await waitFor(function () { return h.focused === 1; }) && h.hrefs.length === 0);
        """
        self.run_recheck("rc_walk_reuse", steps, [review()])

    def test_a_walkthrough_open_on_another_transect_is_focused_and_not_navigated(self):
        steps = r"""
        await mountFresh();
        var h = { name: WALK_NAME, hrefs: [], focused: 0, sessionStorage: { setItem: function () {} },
                  location: { pathname: '/popout/manual-edit', search: '?job=' + JOB + '&psx=other.psx' },
                  focus: function () { this.focused += 1; } };
        window.__HANDLES__[WALK_NAME] = h;
        act('walkthrough').click();
        check(results, 'focused', await waitFor(function () { return h.focused === 1; }));
        check(results, 'not_navigated', h.hrefs.length === 0, JSON.stringify(h.hrefs));
        check(results, 'line', part('open-line').textContent === 'The walkthrough of this project is already open; pick the transect from its Project list.', part('open-line').textContent);
        """
        self.run_recheck("rc_walk_elsewhere", steps, [review()])

    def test_a_blocked_popup_says_so(self):
        steps = r"""
        window.__BLOCK__ = true;
        await mountFresh();
        act('walkthrough').click();
        check(results, 'blocked', /blocked the walkthrough/.test(part('open-line').textContent), part('open-line').textContent);
        check(results, 'error_colour', part('open-line').classList.contains('is-error'));
        """
        self.run_recheck("rc_walk_blocked", steps, [review()])


class Polling(RecheckCase):
    def test_a_passing_recheck_turns_the_lights_green_keeps_typed_text_then_shows_the_new_state(self):
        steps = r"""
        await mountFresh();
        check(results, 'first_lights', qa('.vt-review-check .chip.check-passed').length === 3);
        choose('return'); fill('Half a report.', 'Half instructions.', 'LO');
        var before = calls('GET', PROJECT + '/dossier').length;
        check(results, 'reread', await waitFor(function () { return calls('GET', PROJECT + '/dossier').length >= before + 1; }, 9000));
        check(results, 'six_green', await waitFor(function () { return qa('.vt-review-check .chip.check-passed').length === 6; }, 9000),
              String(qa('.vt-review-check .chip.check-passed').length));
        check(results, 'text_kept', fld('report').value === 'Half a report.' && fld('instructions').value === 'Half instructions.' &&
              q('[data-review-field="decision"][value="return"]').checked);
        check(results, 'badge_still_review', part('state').textContent === 'admin review');
        check(results, 'button_reads_open', act('mark-done').textContent === 'Open the checks window');
        check(results, 'new_state', await waitFor(function () { return part('decision') && part('decision').textContent.indexOf('No decision is open: the transect is marked for upload.') !== -1; }, 12000),
              part('decision') && part('decision').textContent);
        check(results, 'state_badge', part('state').textContent === 'marked for upload', part('state').textContent);
        check(results, 'told_what_happened', line().indexOf('The check again is finished: the transect is now marked for upload.') === 0, line());
        check(results, 'recheck_buttons_gone', !act('mark-done') && !act('walkthrough'));
        await sleep(100);
        var settled = calls('GET', PROJECT + '/dossier').length;
        await sleep(12000);
        check(results, 'polling_stopped', calls('GET', PROJECT + '/dossier').length === settled, calls('GET', PROJECT + '/dossier').length + ' vs ' + settled);
        """
        opened = review(recheck_open=True, checks=six("oowsso"))
        green = review(recheck_open=True, checks=six("oooooo"))
        marked = review(state="upload", decisions=[], can_return_to_review=True, recheck_open=False, checks=six("oooooo"))
        self.run_recheck("rc_poll_pass", steps, [opened, green, marked], budget_ms=90000)

    def test_a_failing_recheck_stays_in_review_and_stops_polling_once_the_check_again_is_closed(self):
        steps = r"""
        await mountFresh();
        act('mark-done').click();
        check(results, 'started', await waitFor(function () { return posts('/done').length === 1; }));
        var n = calls('GET', PROJECT + '/dossier').length;
        check(results, 'polls_after_mark_done', await waitFor(function () { return calls('GET', PROJECT + '/dossier').length >= n + 2; }, 14000));
        check(results, 'new_record_drawn', await waitFor(function () { return qa('.vt-review-check .chip.role-failed').length === 2; }, 14000),
              String(qa('.vt-review-check .chip.role-failed').length));
        check(results, 'closed_record_drawn', await waitFor(function () { return qa('.vt-review-check .chip.role-failed').length === 1; }, 14000));
        check(results, 'still_in_review', part('state').textContent === 'admin review' && !!fld('report'));
        await sleep(100);
        var settled = calls('GET', PROJECT + '/dossier').length;
        await sleep(12000);
        check(results, 'polling_stopped', calls('GET', PROJECT + '/dossier').length === settled, calls('GET', PROJECT + '/dossier').length + ' vs ' + settled);
        """
        opened = review(recheck_open=True)
        failing = review(recheck_open=True, checks=six("owwsos"))
        failed = review(checks=six("oosooo"))
        self.run_recheck("rc_poll_fail", steps, [review(), opened, failing, failed], budget_ms=90000)

    def test_polling_stops_after_a_read_that_shows_the_check_again_closed_in_review(self):
        steps = r"""
        await mountFresh();
        check(results, 'drawn', await waitFor(function () { return qa('.vt-review-check .chip.role-failed').length === 2; }, 9000));
        check(results, 'label_back', await waitFor(function () { return act('mark-done').textContent === 'Mark done'; }, 9000));
        await sleep(100);
        var settled = calls('GET', PROJECT + '/dossier').length;
        await sleep(12000);
        check(results, 'polling_stopped', calls('GET', PROJECT + '/dossier').length === settled, calls('GET', PROJECT + '/dossier').length + ' vs ' + settled);
        """
        self.run_recheck("rc_poll_closed", steps, [review(recheck_open=True), review(checks=six("oososo"))], budget_ms=90000)

    def test_no_polling_when_no_recheck_is_open_and_nothing_was_pressed(self):
        steps = r"""
        await mountFresh();
        var n = calls('GET', PROJECT + '/dossier').length;
        await sleep(12000);
        check(results, 'quiet', calls('GET', PROJECT + '/dossier').length === n, String(calls('GET', PROJECT + '/dossier').length));
        """
        self.run_recheck("rc_poll_quiet", steps, [review()], budget_ms=90000)

    def test_unmount_stops_the_poll(self):
        steps = r"""
        await mountFresh();
        await waitFor(function () { return calls('GET', PROJECT + '/dossier').length >= 2; }, 9000);
        handle.unmount(); handle = null;
        var n = calls('GET', PROJECT + '/dossier').length;
        await sleep(13000);
        check(results, 'stopped', calls('GET', PROJECT + '/dossier').length === n);
        """
        self.run_recheck("rc_poll_unmount", steps, [review(recheck_open=True)], budget_ms=90000)

    def test_the_poll_stops_after_thirty_minutes(self):
        steps = r"""
        var realNow = Date.now.bind(Date); var skew = 0;
        Date.now = function () { return realNow() + skew; };
        await mountFresh();
        await waitFor(function () { return calls('GET', PROJECT + '/dossier').length >= 3; }, 14000);
        skew = 31 * 60 * 1000;
        await sleep(6000);
        var n = calls('GET', PROJECT + '/dossier').length;
        await sleep(13000);
        check(results, 'stopped', calls('GET', PROJECT + '/dossier').length === n, calls('GET', PROJECT + '/dossier').length + ' vs ' + n);
        """
        self.run_recheck("rc_poll_limit", steps, [review(recheck_open=True)], budget_ms=120000)

    def test_a_locked_poll_shows_the_relock_line_and_stops(self):
        steps = r"""
        await mountFresh();
        setDossier([{ status: 401, body: { error: 'locked', need_unlock: true } }]);
        check(results, 'relock', await waitFor(function () { return act('unlock'); }, 9000), host.textContent);
        var n = calls('GET', PROJECT + '/dossier').length;
        await sleep(12000);
        check(results, 'stopped', calls('GET', PROJECT + '/dossier').length === n);
        """
        self.run_recheck("rc_poll_locked", steps, [review(recheck_open=True)], budget_ms=90000)

    def test_a_failed_read_while_polling_keeps_the_pane_as_it_is(self):
        steps = r"""
        await mountFresh();
        setDossier([{ status: 500, body: {} }]);
        await sleep(6500);
        check(results, 'pane_kept', !!fld('report') && qa('.vt-review-check').length === 6 && !part('error'));
        """
        self.run_recheck("rc_poll_error", steps, [review(recheck_open=True)], budget_ms=90000)


if __name__ == "__main__":
    unittest.main()
