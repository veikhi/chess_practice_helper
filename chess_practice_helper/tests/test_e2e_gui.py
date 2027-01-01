"""End-to-end test of the real app window, headless (Qt 'offscreen'), with a real Stockfish.

Only the screen grab is faked: board_parser.grab_logical returns a synthetic picture of whatever position the
test puts on the "screen". Everything else - the scan timer, recognizer, tracker, engine thread, fail-safe
button - is the real code.  Needs: python-chess, PySide6, a Stockfish (engine_downloader fetches one)."""
import random
import time

import numpy as np

import pytest

chess = pytest.importorskip("chess")
pytest.importorskip("PySide6")
from PySide6.QtCore import QTimer                  # noqa: E402
from PySide6.QtWidgets import QApplication      # noqa: E402

import board_parser as B                          # noqa: E402
import config as C                                # noqa: E402
import main as M                                  # noqa: E402
import selftest_recognizer as S                   # noqa: E402

BAD = ("died", "Engine error", "crashed", "Engine failed", "could not be restarted", "legal chess position")


def pump(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


class Screen:
    """What the fake monitor shows."""
    def __init__(self):
        self.img, self._cache = None, {}

    def show(self, board, white_bottom=True):
        key = (board.board_fen(), white_bottom)
        if key not in self._cache:
            pos = {}
            for sq, p in board.piece_map().items():
                f, r = chess.square_file(sq), chess.square_rank(sq)
                pos[(7 - r, f) if white_bottom else (r, 7 - f)] = p.symbol()
            self._cache[key] = S.board(pos, jit=0.4)
        self.img = self._cache[key]

    def grab(self, x, y, w, h, out=None):
        return None if self.img is None else self.img.copy()


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


def _new_helper(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "APP_DIR", tmp_path)
    monkeypatch.setattr(C, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(C, "TEMPLATE_FILE", tmp_path / "templates.npz")
    scr = Screen()
    monkeypatch.setattr(B, "grab_logical", scr.grab)
    h = M.Helper()
    h.logs = []
    orig = h.log
    h.log = lambda m: (h.logs.append(str(m)), orig(m))[1]
    assert pump(lambda: h.engine.engine is not None, 60), "engine never started"
    h.screen = scr
    return h


def _close(h):
    h.scan_timer.stop(); h.poll_timer.stop()
    h.scanner.stop()
    h.engine.stop()
    h.overlay.close(); h.companion.close()


@pytest.fixture
def raw(qapp, tmp_path, monkeypatch):
    """The app as a first-time user sees it: no region, not calibrated."""
    h = _new_helper(tmp_path, monkeypatch)
    yield h
    _close(h)


@pytest.fixture
def env(qapp, tmp_path, monkeypatch):
    h = _new_helper(tmp_path, monkeypatch)
    h.screen.show(chess.Board())
    h.set_region(0, 0, C.BOARD_PX, C.BOARD_PX)
    h.calibrate()
    assert h.rec.ready, h.logs
    yield h
    _close(h)


def same_position(h, board):
    return h.tracker.board.piece_map() == board.piece_map()


def play_to(h, board, white_bottom=True):
    h.screen.show(board, white_bottom)
    assert pump(lambda: same_position(h, board)), f"tracker never matched: {h.tracker.status}"


def got_analysis(h, board):
    return pump(lambda: h.analysis is not None and h.analysis.key == board.epd(), 15)


def no_engine_trouble(h):
    return [m for m in h.logs if any(b in m for b in BAD)]


def test_tracks_a_game_and_gets_hints(env):
    h, b = env, chess.Board()
    for san in ("e4", "e5", "Nf3", "Nc6", "Bb5", "a6", "Ba4", "Nf6", "O-O", "Be7"):
        b.push_san(san)
        play_to(h, b)
    assert got_analysis(h, b) and h.analysis.candidates
    assert not no_engine_trouble(h), h.logs


def test_tracks_a_random_game_with_the_scan_timer_running(env):
    h, b, rnd = env, chess.Board(), random.Random(11)
    for _ in range(40):
        if b.is_game_over():
            break
        b.push(rnd.choice(list(b.legal_moves)))
        play_to(h, b)
    assert got_analysis(h, b) or b.is_game_over()
    assert not no_engine_trouble(h), h.logs


def test_failsafe_recovers_a_lost_game_and_the_engine_survives(env):
    h = env
    target = chess.Board()
    rnd = random.Random(5)
    for _ in range(26):
        target.push(rnd.choice(list(target.legal_moves)))
    h.screen.show(target)                          # the screen jumps far ahead: tracker is hopelessly behind
    h.failsafe(turn=target.turn)
    assert same_position(h, target), h.tracker.status
    assert got_analysis(h, h.tracker.board) and h.analysis.candidates
    assert not no_engine_trouble(h), h.logs
    assert h.engine.engine is not None and pump(lambda: h.engine._job is None)


def test_failsafe_at_the_start_position_is_a_new_game(env):
    h, b = env, chess.Board()
    for san in ("d4", "d5", "c4"):
        b.push_san(san)
        play_to(h, b)
    h.screen.show(chess.Board())
    h.failsafe()
    assert h.tracker.board.fen() == chess.Board().fen()
    assert got_analysis(h, chess.Board()) and not no_engine_trouble(h), h.logs


def test_failsafe_pressed_repeatedly_while_the_game_goes_on(env):
    h, b, rnd = env, chess.Board(), random.Random(3)
    for i in range(12):
        b.push(rnd.choice(list(b.legal_moves)))
        h.screen.show(b)
        if i % 2:
            h.failsafe()                           # mash the button in between moves
        assert pump(lambda: same_position(h, b)), h.tracker.status
    assert got_analysis(h, h.tracker.board)
    assert not no_engine_trouble(h), h.logs


def test_black_at_the_bottom_gets_hints_for_black(env):
    h, b = env, chess.Board()
    h.screen.show(b, white_bottom=False)           # site flipped the board: I'm Black
    h.side_box.setCurrentIndex(2)                  # I play: Black
    assert h.s.white_bottom is False and h.s.my_color == "black" and h.tracker.white_bottom is False
    b.push_san("e4")
    play_to(h, b, white_bottom=False)
    assert got_analysis(h, b)
    assert pump(lambda: bool(h.markers)), "no hints for Black on Black's turn"
    assert h.head_lbl.text().startswith("Your move")
    h.side_box.setCurrentIndex(1)                  # I play: White -> hints switch back
    assert h.s.my_color == "white"


def test_calibrating_on_a_black_at_the_bottom_board_just_works_in_auto(env):
    h, b = env, chess.Board()
    h.screen.show(b, white_bottom=False)
    h.calibrate()
    assert h.s.my_color == "auto" and h.tracker.white_bottom is False and h.side_box.currentIndex() == 0
    b.push_san("d4")
    play_to(h, b, white_bottom=False)
    assert got_analysis(h, b) and pump(lambda: bool(h.markers)), "no hints for Black"


# ---- premoves and cancelled moves
def premove_board(board, san):
    b = board.copy()
    b.turn = not b.turn
    b.push_san(san)
    return b


def test_a_premove_on_screen_is_ignored_and_a_cancelled_one_leaves_no_trace(env):
    h, b = env, chess.Board()
    b.push_san("e4")
    play_to(h, b)
    assert got_analysis(h, b)
    h.screen.show(premove_board(b, "d4"))          # I premove d4 while it is Black's turn
    assert pump(lambda: "Premove" in h.tracker.status), h.tracker.status
    pump(lambda: False, 2.5)                       # just wait: well past the old 1.5 s re-sync delay
    assert h.tracker.board.fen() == b.fen() and h.tracker.history == ["e4"]
    assert h.analysis.key == b.epd()               # hints still belong to the real position
    h.screen.show(b)                               # the site cancels the premove
    pump(lambda: False, 0.5)
    assert h.tracker.board.fen() == b.fen()
    b.push_san("e5")
    play_to(h, b)
    assert h.tracker.history == ["e4", "e5"]
    assert not no_engine_trouble(h), h.logs


def test_a_premove_that_goes_through_is_tracked_with_the_opponents_reply(env):
    h, b = env, chess.Board()
    b.push_san("e4")
    play_to(h, b)
    h.screen.show(premove_board(b, "d4"))
    assert pump(lambda: "Premove" in h.tracker.status)
    b.push_san("e5")
    b.push_san("d4")
    play_to(h, b)
    assert h.tracker.history == ["e4", "e5", "d4"]


def test_a_move_that_vanishes_from_the_screen_is_taken_back(env):
    h, b = env, chess.Board()
    for san in ("e4", "e5", "Nf3"):
        b.push_san(san)
        play_to(h, b)
    before = b.copy()
    b.push_san("Nc6")
    play_to(h, b)
    h.screen.show(before)                          # the registered move disappears again
    assert pump(lambda: h.tracker.board.fen() == before.fen()), h.tracker.status
    assert h.tracker.history == ["e4", "e5", "Nf3"] and "took it back" in h.tracker.status
    assert got_analysis(h, before) and h.analysis.candidates


# ---- Fix / re-scan
def test_fix_restarts_the_engine_and_everything_else(env):
    h, b = env, chess.Board()
    for san in ("e4", "c5", "Nf3"):
        b.push_san(san)
        play_to(h, b)
    assert got_analysis(h, b)
    pid = h.engine.engine.protocol.transport.get_pid()
    h.tracker.board = chess.Board()                # tracking hopelessly lost
    h.tracker.history = ["junk"]
    h.failsafe()
    assert same_position(h, b) and h.tracker.history == ["⟲"]
    assert h.analysis is None or h.analysis.key == b.epd()
    assert pump(lambda: h.engine.engine is not None and h.engine.engine.protocol.transport.get_pid() != pid, 15)
    assert got_analysis(h, h.tracker.board) and h.analysis.candidates      # (a re-sync has no castling rights, so not b.epd())
    assert "Restarted from the screen" in h.tracker.status
    assert not no_engine_trouble(h), h.logs


def test_fix_keeps_trying_while_the_board_is_unreadable_then_succeeds(env, monkeypatch):
    h = env
    monkeypatch.setattr(C, "FAILSAFE_SECONDS", 6.0)
    good = chess.Board()
    rnd = random.Random(8)
    for _ in range(20):
        good.push(rnd.choice(list(good.legal_moves)))
    broken = good.copy()
    for sq in list(broken.pieces(chess.KING, chess.BLACK)):
        broken.remove_piece_at(sq)                 # e.g. a pop-up hides the black king
    h.screen.show(broken)
    QTimer.singleShot(1200, lambda: h.screen.show(good))      # ...and then goes away
    h.failsafe(turn=good.turn)
    assert same_position(h, good), h.tracker.status


def test_fix_says_why_when_the_board_stays_unreadable_and_keeps_the_game(env, monkeypatch):
    h, b = env, chess.Board()
    b.push_san("e4")
    play_to(h, b)
    monkeypatch.setattr(C, "FAILSAFE_SECONDS", 1.0)
    broken = b.copy()
    broken.remove_piece_at(chess.E8)
    h.screen.show(broken)
    h.failsafe()
    assert "Can't read the position" in h.tracker.status and "kings" in h.tracker.status
    assert h.tracker.board.fen() == b.fen()
    h.screen.show(b)                               # and once the board is clear again everything carries on
    b.push_san("e5")
    play_to(h, b)
    assert got_analysis(h, b)


# ---- first-run setup in one click
def test_set_up_board_finds_the_board_and_calibrates_in_one_click(raw, monkeypatch):
    h = raw
    h.screen.show(chess.Board())
    board_img = h.screen.img
    desktop = np.full((700, 900, 3), (32, 34, 40), np.uint8)
    desktop[137:137 + C.BOARD_PX, 211:211 + C.BOARD_PX] = board_img
    monkeypatch.setattr(B, "grab_full_screen", lambda: (desktop, 1.0, (0, 0)))
    assert h.region_lbl.text().startswith("First time")
    h.setup_board()
    assert pump(lambda: h.rec.ready, 15), h.logs
    assert abs(h.s.region[0] - 211) < 4 and abs(h.s.region[1] - 137) < 4
    assert h.region_lbl.text() == "Board ready ✓"
    b = chess.Board()
    b.push_san("e4")
    h.screen.show(b)
    assert pump(lambda: same_position(h, b)), h.tracker.status


# ---- human-like (Maia) hints through the real window
import shutil                                      # noqa: E402

needs_lc0 = pytest.mark.skipif(not shutil.which("lc0"), reason="lc0 not installed")


@needs_lc0
def test_maia_checkbox_gives_human_likely_hints_and_can_be_switched_off(env):
    h, b = env, chess.Board()
    h.human_box.setChecked(True)
    assert pump(lambda: h.engine._human is not None or h.engine._human_cfg is not None, 60), h.logs
    play_to(h, b)
    assert pump(lambda: h.analysis is not None and h.analysis.candidates and h.analysis.candidates[0].prob is not None, 20), h.logs
    assert "Likely at this level" in h.eval_lbl.text()
    assert h.markers and all(c.prob is not None for c in h.analysis.candidates)
    b.push_san("e4")
    play_to(h, b)
    b.push_san("e5")
    play_to(h, b)
    assert pump(lambda: h.rating is not None and h.rating.prob is not None, 20)
    assert "players at this level" in h.rating_lbl.text()
    h.human_box.setChecked(False)                  # back to plain Stockfish hints
    assert pump(lambda: h.analysis is not None and h.analysis.key == b.epd() and
                all(c.prob is None for c in h.analysis.candidates) and h.analysis.candidates, 20)
    assert not no_engine_trouble(h), h.logs


def test_failed_maia_setup_unticks_the_box_and_keeps_stockfish_hints(env, monkeypatch):
    h = env
    def boom(*a, **k):
        raise RuntimeError("lc0 isn't installed (test)")
    monkeypatch.setattr(M, "ensure_human", boom)
    h.human_box.setChecked(True)
    assert pump(lambda: not h.human_box.isChecked(), 10) and h.s.human_hints is False
    b = chess.Board()
    b.push_san("e4")
    play_to(h, b)
    assert got_analysis(h, b) and h.analysis.candidates and all(c.prob is None for c in h.analysis.candidates)
    assert "Human-like hints unavailable" in " ".join(h.logs + [h.log_lbl.text()])


# ---- settings + hotkey through the real window
def test_settings_apply_live_and_the_hotkey_swaps_the_side_to_move(env):
    h = env
    assert h.hotkeys.sequence == "Ctrl+Alt+S"
    before = h.tracker.board.turn
    h.hotkeys.triggered.emit()                              # what the hotkey does
    assert pump(lambda: h.tracker.board.turn != before, 5)
    assert h.tracker.turn_certain
    h.apply_settings(dict(overlay=False, companion=False, only_my_turn=False, maia_topn=2, scan_ms=100,
                          hotkey_swap="Ctrl+Alt+W", assume_castling=False))
    assert h.scan_timer.interval() == 100 and C.MAIA_TOPN == 2 and not C.RESYNC_ASSUME_CASTLING
    assert not h.opt_boxes["overlay"].isChecked() and not h.opt_boxes["only_my_turn"].isChecked()
    assert h.hotkeys.sequence == "Ctrl+Alt+W" and not h.overlay.isVisible()
    h.apply_settings(dict(hotkey_enabled=False))
    assert h.hotkeys.sequence == ""
    C.Settings().apply_to_config()                          # leave the globals as we found them


# ---- the background scanner
import game_state as GS                              # noqa: E402
import test_learning as TL                           # noqa: E402


def test_the_window_stays_responsive_during_a_slow_move_search(env, monkeypatch):
    h, b = env, chess.Board()
    b.push_san("e4")
    play_to(h, b)
    real = GS.find_moves
    def slow(*a, **k):
        time.sleep(0.7)                                # a move search that takes far longer than a frame
        return real(*a, **k)
    monkeypatch.setattr(GS, "find_moves", slow)
    gaps, last = [], [time.perf_counter()]
    ticker = QTimer()
    ticker.setInterval(10)
    ticker.timeout.connect(lambda: (gaps.append(time.perf_counter() - last[0]), last.__setitem__(0, time.perf_counter())))
    ticker.start()
    b.push_san("e5")
    b.push_san("Nf3")                                  # two plies appear at once: needs a real search
    h.screen.show(b)
    assert pump(lambda: same_position(h, b), 15), h.tracker.status
    ticker.stop()
    assert len(gaps) > 20 and max(gaps) < 0.25, f"UI froze for {max(gaps):.2f}s"      # a synchronous search would be 0.7s+


def test_a_scan_that_finishes_after_the_user_reset_the_game_is_dropped(env, monkeypatch):
    h, b = env, chess.Board()
    real = GS.find_moves
    monkeypatch.setattr(GS, "find_moves", lambda *a, **k: (time.sleep(0.8), real(*a, **k))[1])
    b.push_san("e4")
    b.push_san("e5")
    h.screen.show(b)                                   # needs a (slow) search...
    pump(lambda: False, 0.4)
    h.screen.show(chess.Board())                       # ...but meanwhile the user starts over
    h.reset_game()
    assert pump(lambda: pump(lambda: False, 1.4) or True, 5)
    assert h.tracker.history == [] and h.tracker.board.fen() == chess.Board().fen()
    assert not no_engine_trouble(h), h.logs


def test_the_app_learns_what_a_glowing_king_looks_like_while_you_play(env):
    h, b = env, chess.Board()
    for san in ("e4", "e5", "Nf3"):
        b.push_san(san)
        play_to(h, b)
    h.screen.show(b)
    h.screen.img = TL.glow(h.screen.img, 7, 4)         # a check glow appears behind the white king
    assert pump(lambda: h.rec.learned is not None and h.rec.learned.any(), 10), h.tracker.status
    assert pump(lambda: h.grid and h.grid[7][4] == "K" and (7, 4) not in h.unsure, 10)
    assert same_position(h, b) and any("Learned a new look" in m for m in h.logs)
    assert h.scanner.dirty or C.TEMPLATE_FILE.exists()
    h.scanner.save_now()
    assert C.TEMPLATE_FILE.exists()


# ---- eval bar, tags, theme, idle throttling through the real window
import evalfmt                                       # noqa: E402
import overlay as OV                                 # noqa: E402
from engine_manager import Rating                    # noqa: E402


def test_the_eval_bar_shows_mate_and_the_only_move_tag(env):
    h = env
    mate_in_1 = chess.Board("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1")           # Ra8# is the only move that does it
    h.screen.show(mate_in_1)
    h.failsafe(turn=chess.WHITE)
    assert got_analysis(h, h.tracker.board)
    assert pump(lambda: h.overlay.eval_state is not None, 5)
    s = h.overlay.eval_state
    assert evalfmt.badge(s["cp"]) == "M1" and s["tag"] == "!"                  # mate in 1, and the only move to play it
    assert h.companion.eval_state == s and h.companion.last_move is None
    assert not no_engine_trouble(h), h.logs


def test_the_last_moves_quality_tag_replaces_the_only_move_tag(env):
    h, b = env, chess.Board()
    b.push_san("e4")
    play_to(h, b)
    assert got_analysis(h, b)
    h.rating = Rating(chess.Move.from_uci("e2e4"), "e4", "blunder", 450, True)
    h.refresh()
    assert h.overlay.eval_state["tag"] == "??" and h.overlay.eval_state["kind"] == "blunder"
    assert h.companion.last_move == chess.Move.from_uci("e2e4")               # highlighted on the companion board
    h.rating = Rating(chess.Move.from_uci("e2e4"), "e4", "inaccurate", 80, True)
    h.refresh()
    assert h.overlay.eval_state["tag"] == "?!"


def test_the_bar_can_be_switched_off_and_never_moves_the_scanned_region(env):
    h = env
    x, y, w, hh = h.s.region
    g = h.overlay.geometry()
    assert (g.x(), g.width()) == (int(x) - OV.BAR_W, int(w) + OV.BAR_W)       # the bar hangs off the board's left edge...
    assert h.overlay.board_rect().x() == OV.BAR_W                             # ...and the board part is exactly the scanned region
    h.apply_settings(dict(eval_bar=False, companion_theme="classic"))
    g = h.overlay.geometry()
    assert (g.x(), g.width()) == (int(x), int(w)) and h.overlay.eval_state is None
    assert h.companion.theme_name == "classic" and not h.companion.show_bar
    h.apply_settings(dict(eval_bar=True, companion_theme="icy"))
    assert h.companion.theme_name == "icy" and h.companion.show_bar


def test_idle_throttling_slows_the_real_scan_and_snaps_back(env, monkeypatch):
    h = env
    monkeypatch.setattr(C, "IDLE_AFTER_S", 0.4)
    assert pump(lambda: h.scan_timer.interval() == C.IDLE_MS, 5), h.scan_timer.interval()
    b = chess.Board()
    b.push_san("e4")
    h.screen.show(b)                                                           # a piece moves on screen
    assert pump(lambda: h.scan_timer.interval() == C.SCAN_MS, 2)               # back to full speed within one relaxed tick
    assert pump(lambda: same_position(h, b), 5), h.tracker.status
    assert pump(lambda: h.scan_timer.interval() == C.IDLE_MS, 5)               # and relaxed again once it sits still
