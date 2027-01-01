import math

import pytest

chess = pytest.importorskip("chess")
pytest.importorskip("PySide6")
from PySide6.QtCore import QRectF                     # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter    # noqa: E402
from PySide6.QtWidgets import QApplication            # noqa: E402

import config as C                                    # noqa: E402
import overlay as O                                   # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def mv(u, lab="best"):
    return chess.Move.from_uci(u), lab


def centre(sq, wb=True):
    return O._xy(chess.parse_square(sq), wb)


def test_straight_arrows_stop_outside_the_from_and_to_squares():
    (_, pts), = O.arrow_paths([mv("a1h8")], True)
    (x0, y0), (x1, y1) = pts
    assert math.hypot(x0 - centre("a1")[0], y0 - centre("a1")[1]) == pytest.approx(O.TRIM)
    assert math.hypot(x1 - centre("h8")[0], y1 - centre("h8")[1]) == pytest.approx(O.TRIM)


def test_knight_moves_are_drawn_as_an_L_long_leg_first():
    (_, pts), = O.arrow_paths([mv("g1f3")], True, trim=0)          # up 2, left 1
    assert len(pts) == 3
    assert pts[1] == pytest.approx((centre("g1")[0], centre("f3")[1]))      # elbow sits on g3: straight up first
    (_, pts), = O.arrow_paths([mv("b1d2")], True, trim=0)          # right 2, up 1
    assert pts[1] == pytest.approx((centre("d2")[0], centre("b1")[1]))      # elbow on d1: along the rank first
    (_, pts), = O.arrow_paths([mv("g1f3")], False, trim=0)         # board flipped: same shape, mirrored
    assert pts[1] == pytest.approx((centre("g1", False)[0], centre("f3", False)[1]))


def test_overlay_knight_arrow_ends_outside_the_target_but_leaves_something_to_see():
    (_, pts), = O.arrow_paths([mv("g1f3")], True)                  # trimmed, as drawn on the real board
    tx, ty = centre("f3")
    ex, ey = pts[-1]
    assert max(abs(ex - tx), abs(ey - ty)) > 0.5                   # head stops outside the f3 square
    assert math.hypot(pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1]) >= 0.2


def test_arrows_from_the_same_square_in_the_same_direction_get_parallel_lanes():
    paths = dict((i, p) for i, (_, p) in enumerate(O.arrow_paths([mv("d1d3"), mv("d1d5", "good")], True)))
    (a0, a1), (b0, b1) = paths[0], paths[1]
    assert abs((a0[0] - b0[0])) == pytest.approx(O.LANE) and abs(a1[0] - b1[0]) == pytest.approx(O.LANE)   # parallel, one lane apart
    assert a0[1] == pytest.approx(b0[1])                                                                   # same start height
    three = O.arrow_paths([mv("d1d3"), mv("d1d4"), mv("d1d6")], True)
    xs = sorted(p[0][0] for _, p in three)
    assert xs[1] - xs[0] == pytest.approx(O.LANE) and xs[2] - xs[1] == pytest.approx(O.LANE)


def test_arrows_in_different_directions_or_from_different_squares_are_left_alone():
    paths = O.arrow_paths([mv("d1d4"), mv("d1h5", "good"), mv("e1e4", "good")], True)
    assert paths[0][1][0][0] == pytest.approx(centre("d1")[0])      # the d-file arrow stays centred on the file
    assert paths[2][1][0][0] == pytest.approx(centre("e1")[0])
    dx, dy = centre("h5")[0] - centre("d1")[0], centre("h5")[1] - centre("d1")[1]
    start = paths[1][1][0]                                          # the diagonal still starts exactly on its own line
    assert (start[0] - centre("d1")[0]) * dy - (start[1] - centre("d1")[1]) * dx == pytest.approx(0, abs=1e-9)


def test_covered_squares_follow_the_painted_shapes():
    cov = O.covered_squares([mv("g1f3")], True)                    # L: up the g-file, then across
    assert chess.G2 in cov and chess.G3 in cov                      # the long leg
    assert chess.G1 not in cov and chess.F3 not in cov              # from/to squares are never "covered"
    assert chess.E5 not in cov and chess.H6 not in cov              # nothing on the diagonal a straight line would have used
    lane = O.covered_squares([mv("d1d3"), mv("d1d6", "good")], True)
    assert chess.D2 in lane and chess.D4 in lane and chess.D5 in lane


def render(markers, trim, wb=True, side=480):
    img = QImage(side, side, QImage.Format.Format_ARGB32)
    img.fill(0)
    p = QPainter(img)
    O.draw_markers(p, QRectF(0, 0, side, side), markers, wb, trim=trim)
    p.end()
    return img


def square_has_ink(img, sq, wb=True, inner=0.15):
    """Any drawn pixel strictly inside a square (ignoring the frame ring at its edge)?"""
    s = img.width() / 8
    cx, cy = O._xy(chess.parse_square(sq), wb)
    grid = (-0.3, -0.17, -0.085, 0, 0.085, 0.17, 0.3)
    for fx in grid:
        for fy in grid:
            if (img.pixel(int((cx + fx) * s), int((cy + fy) * s)) >> 24) & 0xFF > 0:
                return True
    return False


def test_painted_arrow_leaves_its_own_from_and_to_square_interiors_clean_on_the_real_board(qapp):
    img = render([mv("g1f3"), mv("d1d4", "good"), mv("d1d6", "inaccurate")], O.TRIM)
    for sq in ("g1", "f3", "d1", "d6"):                                # d4 is crossed by the d1-d6 arrow, so it isn't clean
        assert not square_has_ink(img, sq), f"arrow ink inside {sq}"
    assert square_has_ink(img, "g2") and square_has_ink(img, "g3")      # the knight's long leg is really there
    assert square_has_ink(img, "d2") and square_has_ink(img, "d5")


def test_a_square_crossed_by_another_arrow_counts_as_covered_even_if_it_is_a_target():
    cov = O.covered_squares([mv("d1d4", "good"), mv("d1d6", "inaccurate")], True)
    assert chess.D4 in cov                                              # target of one arrow, painted over by the other
    assert chess.D6 not in cov and chess.D1 not in cov                  # nothing crosses these
    img = render([mv("d1d4", "good"), mv("d1d6", "inaccurate")], O.TRIM)
    assert square_has_ink(img, "d4") and chess.D4 in cov                # what is painted is what the tracker ignores


def test_what_the_tracker_ignores_is_what_is_painted(qapp):
    """For a crowded set of arrows: every square that shows ink inside (away from its own frame) is in covered_squares."""
    ms = [mv("g1f3"), mv("d1d4", "good"), mv("d1d6", "inaccurate"), mv("c1g5", "good"), mv("b1c3", "good")]
    cov = O.covered_squares(ms, True)
    img = render(ms, O.TRIM)
    framed = {sq for m, _ in ms for sq in (m.from_square, m.to_square)}
    for sq in chess.SQUARES:
        if square_has_ink(img, chess.square_name(sq)) and sq not in framed:
            assert sq in cov, f"{chess.square_name(sq)} has ink but isn't covered"


def test_companion_style_arrows_run_centre_to_centre(qapp):
    img = render([mv("g1f3")], 0.0)
    assert square_has_ink(img, "g1") and square_has_ink(img, "f3") and square_has_ink(img, "g3")
