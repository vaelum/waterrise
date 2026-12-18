"""The user's consent before a restart (p-waaxaw s6-4), on a fake clock: the
countdown, Restart now, Not now and the ask again, and no window at all."""

import threading
import time

from waterrise import appserve


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class R:
    def __init__(self, *reasons):
        self.id = "r1"
        self.reasons = [{"reason": x, "thread": "c1"} for x in reasons]


def _asking(consent, item="a-abc123", **kw):
    got = {}
    t = threading.Thread(target=lambda: got.update(how=consent.ask(item, R("vite.config changed"), **kw)))
    t.start()
    for _ in range(100):
        if consent.view(item)["pending"] or "how" in got:
            break
        time.sleep(0.01)
    return t, got


def _settle(t, got, timeout=2.0):
    t.join(timeout)
    return got.get("how")


def test_no_answer_restarts_when_the_countdown_ends():
    clock = Clock()
    c = appserve.Consent(clock, tick=0.01)
    t, got = _asking(c, is_open=lambda: True)
    v = c.view("a-abc123")
    assert v["pending"] and v["remaining"] == 10 and v["reasons"][0]["reason"] == "vite.config changed"
    clock.t += 9.5
    time.sleep(0.05)
    assert t.is_alive() and c.view("a-abc123")["remaining"] == 0.5
    clock.t += 0.6
    assert _settle(t, got) == "countdown"
    assert c.view("a-abc123") == {"pending": False}


def test_not_now_asks_again_after_the_snooze_and_restart_now_goes_at_once():
    clock = Clock()
    c = appserve.Consent(clock, tick=0.01)
    t, got = _asking(c, is_open=lambda: True)
    clock.t += 4
    assert c.answer("a-abc123", "later")
    v = c.view("a-abc123")
    assert v["remaining"] is None and v["asks_again_in"] == 120
    clock.t += 119                              # the countdown would long be over: it is not running
    time.sleep(0.05)
    assert t.is_alive()
    clock.t += 1.5                              # asked again, with a new countdown
    time.sleep(0.05)
    v = c.view("a-abc123")
    assert v["asks_again_in"] is None and 9 < v["remaining"] <= 10
    clock.t += 3
    assert c.answer("a-abc123", "later")        # and again Not now; then Restart now from the pill
    time.sleep(0.05)
    assert t.is_alive()
    assert c.answer("a-abc123", "now")
    assert _settle(t, got) == "now"
    assert not c.answer("a-abc123", "now")      # nothing left to answer


def test_the_time_left_is_the_services_so_a_reload_keeps_it():
    clock = Clock()
    c = appserve.Consent(clock, tick=0.01)
    t, got = _asking(c, is_open=lambda: True, countdown=10)
    clock.t += 6.5
    # A reloaded page asks again: it gets what is left, not a new 10 s.
    assert c.view("a-abc123")["remaining"] == 3.5
    clock.t += 4
    assert _settle(t, got) == "countdown"


def test_with_no_window_it_goes_at_once_and_a_closed_window_ends_the_wait():
    c = appserve.Consent(Clock(), tick=0.01)
    assert c.ask("a-abc123", R("x"), is_open=lambda: False) == "no window"
    open_ = [True]
    t, got = _asking(c, is_open=lambda: open_[0])
    open_[0] = False
    assert _settle(t, got) == "closed"


def test_the_signature_changes_with_the_ask():
    clock = Clock()
    c = appserve.Consent(clock, tick=0.01)
    before = c.signature("a-abc123")
    t, got = _asking(c, is_open=lambda: True)
    asked = c.signature("a-abc123")
    assert asked != before
    c.answer("a-abc123", "later")
    assert c.signature("a-abc123") != asked
    c.answer("a-abc123", "now")
    _settle(t, got)
