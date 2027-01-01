"""Regression: the exact positions that used to kill a real Stockfish must be handled without the engine dying."""
import time

import pytest

chess = pytest.importorskip("chess")
from engine_manager import EngineManager         # noqa: E402
from test_rules import IMPOSSIBLE                # noqa: E402


@pytest.fixture(scope="module")
def stockfish():
    try:
        from engine_downloader import ensure_engine
        return ensure_engine()
    except Exception as e:                       # offline machine without Stockfish
        pytest.skip(f"no Stockfish available: {e}")


def collect(m, n_analyses, timeout=20):
    got, end = [], time.time() + timeout
    while time.time() < end and sum(i[0] == "analysis" for i in got) < n_analyses:
        got += m.poll()
        time.sleep(0.02)
    return got


def test_impossible_positions_never_kill_real_stockfish(stockfish):
    m = EngineManager()
    m.set_elo(1000)
    m.start(stockfish)
    try:
        for fen in IMPOSSIBLE:
            m.request(chess.Board(fen))
            msgs = collect(m, 1)
            assert not any("died" in str(i[1]) or "crashed" in str(i[1]) for i in msgs), msgs
            assert any(i[0] == "error" and "legal" in i[1] for i in msgs)
        m.request(chess.Board())                   # and the engine is still perfectly usable
        a = next(i[1] for i in collect(m, 1) if i[0] == "analysis")
        assert a.candidates
    finally:
        m.stop()


def test_only_move_flag_and_mate_scores(stockfish):
    """A mate in 1 that only one move delivers is an 'only move' with a mate-score; the start position is neither."""
    m = EngineManager()
    m.set_elo(1200)
    m.start(stockfish)
    try:
        m.request(chess.Board("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1"))
        a = next(i[1] for i in collect(m, 1) if i[0] == "analysis")
        assert a.only_move and a.eval_white >= 9990
        m.request(chess.Board())
        a = next(i[1] for i in collect(m, 1) if i[0] == "analysis")
        assert not a.only_move and abs(a.eval_white) < 150
    finally:
        m.stop()
