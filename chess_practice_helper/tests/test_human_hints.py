"""Human-like (Maia) hints, against real lc0 + Maia networks + Stockfish. Skips where lc0 isn't installed."""
import os
import shutil
import signal
import time

import pytest

chess = pytest.importorskip("chess")
import config as C                                # noqa: E402
from engine_manager import EngineManager          # noqa: E402
from human_model import HumanModel                # noqa: E402

LC0 = shutil.which("lc0")
pytestmark = pytest.mark.skipif(not LC0, reason="lc0 not installed")


@pytest.fixture(scope="module")
def wdir():
    from human_downloader import ensure_maia_weights
    try:
        return ensure_maia_weights()
    except Exception as e:
        pytest.skip(f"Maia weights unavailable: {e}")


@pytest.fixture(scope="module")
def stockfish():
    from engine_downloader import ensure_engine
    try:
        return ensure_engine()
    except Exception as e:
        pytest.skip(f"no Stockfish: {e}")


@pytest.fixture
def mgr(stockfish, wdir):
    m = EngineManager()
    m.set_elo(1200)
    m.start(stockfish)
    t = time.time()
    while m.engine is None and time.time() - t < 30:
        time.sleep(0.05)
    yield m
    m.stop()


def wait(m, pred, timeout=20):
    got, end = [], time.time() + timeout
    while time.time() < end:
        got += m.poll()
        if any(pred(i) for i in got):
            return got
        time.sleep(0.02)
    raise AssertionError(f"timed out; got {got}")


def analysis_of(got):
    return next(i[1] for i in got if i[0] == "analysis")


def test_policy_is_a_proper_distribution_over_legal_moves(wdir):
    h = HumanModel(LC0, wdir)
    h.start()
    try:
        for fen in (chess.STARTING_FEN, "r1bqk2r/pppp1ppp/2n2n2/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 0 1",
                    "8/P7/8/8/8/8/8/k1K5 w - - 0 1"):
            b = chess.Board(fen)
            h.set_level(1200)
            pol = h.policy(b)
            assert abs(sum(p for _, p in pol) - 1) < 0.02
            assert all(m in b.legal_moves for m, _ in pol)
            assert [p for _, p in pol] == sorted((p for _, p in pol), reverse=True)
        assert b.san(pol[0][0]).startswith("a8=")          # promotes
    finally:
        h.close()


def test_levels_use_different_networks(wdir):
    h = HumanModel(LC0, wdir)
    h.start()
    try:
        b = chess.Board("r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4")
        h.set_level(1100)
        a = h.policy(b)
        h.set_level(1300)
        c = h.policy(b)
        h.set_level(1100)
        assert a != c and h.policy(b) == a                  # nets differ, and results are repeatable
    finally:
        h.close()


def test_hints_are_human_likely_moves_graded_by_stockfish(mgr, wdir):
    mgr.enable_human(LC0, wdir)
    mgr.request(chess.Board())
    got = wait(mgr, lambda i: i[0] == "analysis")
    cands = analysis_of(got).candidates
    assert cands and all(c.prob is not None for c in cands)
    assert [c.prob for c in cands] == sorted((c.prob for c in cands), reverse=True)
    assert all(c.label in ("best", "good", "inaccurate") for c in cands)
    assert cands[0].move in (chess.Move.from_uci("e2e4"), chess.Move.from_uci("d2d4"))   # what humans actually play
    assert any(i[0] == "status" and "Human-like" in i[1] for i in got)


def test_rating_includes_how_often_players_choose_the_move(mgr, wdir):
    mgr.enable_human(LC0, wdir)
    prev = chess.Board()
    b = prev.copy()
    b.push_san("e4")
    mgr.request(b, prev, chess.Move.from_uci("e2e4"))
    got = wait(mgr, lambda i: i[0] == "rating")
    r = next(i[1] for i in got if i[0] == "rating")
    assert r.prob is not None and 0.3 < r.prob <= 1.0


def test_without_maia_hints_are_unchanged(mgr):
    mgr.request(chess.Board())
    cands = analysis_of(wait(mgr, lambda i: i[0] == "analysis")).candidates
    assert cands and all(c.prob is None for c in cands)


def test_missing_lc0_falls_back_to_stockfish_hints(mgr, wdir):
    mgr.enable_human("/no/such/lc0", wdir)
    mgr.request(chess.Board())
    got = wait(mgr, lambda i: i[0] == "analysis")
    assert any(i[0] == "human_off" for i in got) and any(i[0] == "error" and "Human-like" in i[1] for i in got)
    assert analysis_of(got).candidates                      # Stockfish hints still arrive


def test_lc0_dying_mid_session_falls_back_and_stockfish_keeps_working(mgr, wdir):
    mgr.enable_human(LC0, wdir)
    mgr.request(chess.Board())
    wait(mgr, lambda i: i[0] == "analysis")
    os.kill(mgr._human.engine.protocol.transport.get_pid(), signal.SIGKILL)
    time.sleep(0.3)
    b = chess.Board()
    b.push_san("d4")
    mgr.request(b)
    got = wait(mgr, lambda i: i[0] == "analysis")
    assert any(i[0] == "human_off" for i in got)
    assert analysis_of(got).candidates and all(c.prob is None for c in analysis_of(got).candidates)
    mgr.request(chess.Board())                              # and the engine keeps working afterwards
    assert analysis_of(wait(mgr, lambda i: i[0] == "analysis")).candidates


def test_slider_picks_the_nearest_net(mgr, wdir):
    assert [C.maia_level(e) for e in (1000, 1049, 1050, 1200, 1300)] == [1100, 1100, 1100, 1200, 1300]
    mgr.enable_human(LC0, wdir)
    for elo, level in ((1000, 1100), (1300, 1300), (1200, 1200)):
        mgr.set_elo(elo)
        mgr.request(chess.Board())
        wait(mgr, lambda i: i[0] == "analysis")
        assert mgr._human.level == level


def test_castling_is_a_candidate_for_both_sides(wdir):
    """lc0 reports castling as king-takes-rook; it must come back as the real castling move with its probability."""
    h = HumanModel(LC0, wdir)
    h.start()
    try:
        h.set_level(1200)
        w = chess.Board("r1bqk2r/pppp1ppp/2n2n2/2b1p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 0 1")
        pol = dict(h.policy(w))
        assert chess.Move.from_uci("e1g1") in pol and pol[chess.Move.from_uci("e1g1")] > 0.05
        assert abs(sum(pol.values()) - 1) < 0.02
        b = chess.Board("r3k2r/pppqbppp/2n1bn2/3pp3/3PP3/2N1BN2/PPPQBPPP/R3K2R b KQkq - 0 1")
        pol = dict(h.policy(b))
        assert chess.Move.from_uci("e8g8") in pol and chess.Move.from_uci("e8c8") in pol
        assert abs(sum(pol.values()) - 1) < 0.02
    finally:
        h.close()
