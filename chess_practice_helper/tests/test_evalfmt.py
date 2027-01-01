import pytest

import evalfmt as E


@pytest.mark.parametrize("cp,text", [(0, "0.0"), (3, "0.0"), (-6, "-0.1"), (42, "+0.4"), (420, "+4.2"), (-31, "-0.3"),
                                     (1250, "+12"), (-2600, "-26"), (9997, "M3"), (-9998, "-M2"), (10000 - 12, "M12"),
                                     (9500, "+95")])
def test_badge(cp, text):
    assert E.badge(cp) == text


def test_mate_detection_does_not_swallow_big_but_ordinary_scores():
    assert E.mate_moves(9997) == 3 and E.mate_moves(-9990) == 10
    assert E.mate_moves(5000) is None and E.mate_moves(0) is None


def test_bar_fill_is_monotonic_symmetric_and_full_on_mate():
    shares = [E.white_share(cp) for cp in (-900, -300, -100, 0, 100, 300, 900)]
    assert shares == sorted(shares) and abs(shares[3] - 0.5) < 1e-9
    assert E.white_share(250) == pytest.approx(1 - E.white_share(-250))
    assert 0.6 < E.white_share(150) < 0.7                      # Lichess: +1.5 is roughly 65% for White
    assert E.white_share(9997) == 1.0 and E.white_share(-9997) == 0.0


def test_tags():
    assert E.tag("inaccurate") == ("?!", "inaccurate") and E.tag("mistake") == ("?", "mistake")
    assert E.tag("blunder") == ("??", "blunder")
    assert E.tag("best", True) == ("!", "best")                  # a fine last move, but an only move now
    assert E.tag("blunder", True)[0] == "??"                     # the quality of the last move wins
    assert E.tag("good", False) == ("", None) and E.tag(None) == ("", None)
