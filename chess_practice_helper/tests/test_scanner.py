"""Adaptive scan rate: relaxed while the board sits still, instant return to full speed on any change."""
import numpy as np
import pytest

import config as C
import scanner as S


class _Tracker:
    fail, _premove = 0, None


class _Owner:
    tracker = _Tracker()


@pytest.fixture
def sc(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(S.time, "monotonic", lambda: clock[0])
    s = S.Scanner(_Owner())
    s.clock = clock
    monkeypatch.setattr(C, "IDLE_THROTTLE", True)
    return s


def frame(v=0):
    f = np.zeros((384, 384, 3), np.uint8)
    f[:] = v
    return f


def test_scan_slows_down_only_after_the_board_has_been_still_for_a_while(sc):
    assert sc.submit(frame()) == C.SCAN_MS                                   # first picture: counts as a change
    sc.clock[0] += C.IDLE_AFTER_S - 0.1
    assert sc.submit(frame()) == C.SCAN_MS                                   # not still for long enough yet
    sc.clock[0] += 0.2
    assert sc.submit(frame()) == C.IDLE_MS                                   # now relaxed
    sc.clock[0] += 60
    assert sc.submit(frame()) == C.IDLE_MS


def test_the_first_change_snaps_straight_back_to_full_speed(sc):
    sc.submit(frame())
    sc.clock[0] += C.IDLE_AFTER_S + 1
    assert sc.submit(frame()) == C.IDLE_MS
    moved = frame()
    moved[100:160, 100:160] = 255                                            # a piece moved
    assert sc.submit(moved) == C.SCAN_MS
    assert sc.submit(moved) == C.SCAN_MS                                     # and it stays fast until still again
    sc.clock[0] += C.IDLE_AFTER_S + 0.1
    assert sc.submit(moved) == C.IDLE_MS


def test_capture_noise_is_not_a_change(sc):
    sc.submit(frame())
    sc.clock[0] += C.IDLE_AFTER_S + 1
    noisy = frame()
    noisy[0, 0, 0] = 1                                                       # one pixel flickers by 1/255
    assert sc.submit(noisy) == C.IDLE_MS


def test_never_relaxed_while_the_tracker_is_sorting_something_out(sc):
    sc.submit(frame())
    sc.clock[0] += C.IDLE_AFTER_S + 5
    sc.h.tracker.fail = 3                                                    # an unexplained position: re-sync countdown
    assert sc.submit(frame()) == C.SCAN_MS
    sc.h.tracker.fail, sc.h.tracker._premove = 0, ("pic", "pos", 0.0)        # a premove is on screen
    assert sc.submit(frame()) == C.SCAN_MS
    sc.h.tracker._premove = None
    assert sc.submit(frame()) == C.IDLE_MS


def test_throttling_can_be_switched_off_and_a_resize_counts_as_change(sc, monkeypatch):
    sc.submit(frame())
    sc.clock[0] += C.IDLE_AFTER_S + 5
    assert sc.submit(frame()) == C.IDLE_MS
    monkeypatch.setattr(C, "IDLE_THROTTLE", False)
    assert sc.submit(frame()) == C.SCAN_MS
    monkeypatch.setattr(C, "IDLE_THROTTLE", True)
    assert sc.submit(np.zeros((480, 480, 3), np.uint8)) == C.SCAN_MS         # different size = different region = change
