import sys
import time
from pathlib import Path

import pytest

chess = pytest.importorskip("chess")
from engine_manager import EngineManager        # noqa: E402

FAKE = str(Path(__file__).with_name("fake_uci_engine.py"))
START_POISON = "PPPPPPPP/RNBQKBNR"               # only in the start position's FEN, not after 1.e4


@pytest.fixture
def mgr():
    m = EngineManager()
    yield m
    m.stop()


def start(m):
    m.start([sys.executable, FAKE])
    return wait(m, lambda it: it[0] == "status" and "ready" in it[1])


def wait(m, pred, timeout=15):
    """Collect engine messages until pred(item) is true for one of them."""
    got, end = [], time.time() + timeout
    while time.time() < end:
        got += m.poll()
        if any(pred(i) for i in got):
            return got
        time.sleep(0.05)
    raise AssertionError(f"timed out; got: {got}")


def is_analysis(item):
    return item[0] == "analysis"


def test_normal_analysis(mgr):
    start(mgr)
    mgr.request(chess.Board())
    got = wait(mgr, is_analysis)
    a = next(i[1] for i in got if is_analysis(i))
    assert a.candidates and a.candidates[0].label == "best"


def test_survives_a_one_off_crash(mgr, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_CRASH_MARKER", str(tmp_path / "crashed"))
    start(mgr)
    mgr.request(chess.Board())
    got = wait(mgr, is_analysis)
    assert any(i[0] == "status" and "restarting" in i[1] for i in got), got
    assert next(i[1] for i in got if is_analysis(i)).candidates
    mgr.request(chess.Board())                       # and it keeps working afterwards
    wait(mgr, is_analysis)


def test_poison_position_is_skipped_and_engine_stays_usable(mgr, monkeypatch):
    monkeypatch.setenv("FAKE_POISON", START_POISON)
    start(mgr)
    mgr.request(chess.Board())
    got = wait(mgr, lambda i: i[0] == "error" and "crashed twice" in i[1])
    assert any(is_analysis(i) and not i[1].candidates for i in got)      # UI isn't left waiting
    after = chess.Board()
    after.push_san("e4")
    mgr.request(after)
    a = next(i[1] for i in wait(mgr, is_analysis) if is_analysis(i))
    assert a.candidates


def test_impossible_position_never_reaches_the_engine(mgr):
    start(mgr)
    b = chess.Board(None)
    b.set_piece_map({chess.E1: chess.Piece.from_symbol("K"), chess.A1: chess.Piece.from_symbol("K"),
                     chess.E8: chess.Piece.from_symbol("k")})
    mgr.request(b)
    got = wait(mgr, lambda i: i[0] == "error")
    assert "legal" in next(i[1] for i in got if i[0] == "error")
    assert any(is_analysis(i) and not i[1].candidates for i in got)


def test_reset_restarts_the_engine_and_it_keeps_working(mgr):
    start(mgr)
    mgr.request(chess.Board())
    wait(mgr, is_analysis)
    pid_before = mgr.engine.protocol.transport.get_pid()
    mgr.reset()
    mgr.request(chess.Board())
    got = wait(mgr, is_analysis)
    assert any(i[0] == "status" and "restarted" in i[1] for i in got)
    assert mgr.engine.protocol.transport.get_pid() != pid_before
    assert next(i[1] for i in got if is_analysis(i)).candidates
