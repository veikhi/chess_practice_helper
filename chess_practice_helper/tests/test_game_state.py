import random

import pytest

chess = pytest.importorskip("chess")
import config as C                               # noqa: E402
from game_state import GameTracker               # noqa: E402


def to_grid(board, white_bottom=True):
    """8x8 symbols in screen orientation, as the board parser would produce them."""
    g = [[None] * 8 for _ in range(8)]
    for r in range(8):
        for c in range(8):
            sq = chess.square(c, 7 - r) if white_bottom else chess.square(7 - c, r)
            p = board.piece_at(sq)
            g[r][c] = p.symbol() if p else None
    return g


def random_game(plies, seed):
    rnd, b = random.Random(seed), chess.Board()
    for _ in range(plies):
        if b.is_game_over():
            break
        b.push(rnd.choice(list(b.legal_moves)))
    return b


def test_tracks_a_whole_game_move_by_move():
    rnd, b, t = random.Random(7), chess.Board(), GameTracker()
    for _ in range(60):
        if b.is_game_over():
            break
        b.push(rnd.choice(list(b.legal_moves)))
        t.update(to_grid(b))
        assert t.board.piece_map() == b.piece_map()


def test_reconstructs_a_missed_move():
    b, t = chess.Board(), GameTracker()
    for san in ("e4", "e5", "Nf3"):
        b.push_san(san)
    t.update(to_grid(b))                              # three plies appeared between two scans
    assert t.board.piece_map() == b.piece_map()


def test_detects_board_flip_and_new_game():
    b, t = random_game(10, 3), GameTracker()
    for mv in b.move_stack:
        t.board.push(mv)
    t.update(to_grid(b, white_bottom=False))
    assert t.white_bottom is False and t.board.piece_map() == b.piece_map()
    t.update(to_grid(chess.Board(), white_bottom=False))
    assert t.board.piece_map() == chess.Board().piece_map()


# ---- fail-safe: hard_resync
def test_hard_resync_start_position_is_a_proper_new_game():
    t = GameTracker()
    for mv in random_game(14, 1).move_stack:
        t.board.push(mv)
    ev = t.hard_resync(to_grid(chess.Board()))
    assert ev == {"type": "reset"}
    assert t.board.fen() == chess.Board().fen()      # castling rights included


def test_hard_resync_rebuilds_a_middlegame_from_the_screen():
    target = random_game(24, 5)
    t = GameTracker()                                 # still at the start position: totally out of sync
    ev = t.hard_resync(to_grid(target), turn=target.turn)
    assert ev == {"type": "resync"}
    assert t.board.piece_map() == target.piece_map() and t.board.turn == target.turn
    assert t.history == ["⟲"] and "Restarted from the screen" in t.status


def test_hard_resync_works_when_black_is_at_the_bottom():
    target = random_game(24, 9)
    t = GameTracker()
    t.white_bottom = False
    assert t.hard_resync(to_grid(target, white_bottom=False), turn=target.turn)
    assert t.board.piece_map() == target.piece_map()


def test_hard_resync_on_an_unreadable_position_keeps_the_old_game():
    t = GameTracker()
    t.board.push_san("e4")
    t.history = ["e4"]
    broken = to_grid(random_game(20, 2))
    for r in range(8):                                # erase every black king
        for c in range(8):
            if broken[r][c] == "k":
                broken[r][c] = None
    before = t.board.fen()
    assert t.hard_resync(broken) is None
    assert t.board.fen() == before and t.history == ["e4"]


def test_hard_resync_fills_unreadable_squares_from_the_tracked_position():
    target = random_game(20, 4)
    t = GameTracker()
    t.board = target.copy()
    grid = to_grid(target)
    king = target.king(target.turn)
    r, c = 7 - chess.square_rank(king), chess.square_file(king)
    grid[r][c] = None                                 # e.g. a check glow the parser couldn't read
    assert t.hard_resync(grid, turn=target.turn, unsure={(r, c)})
    assert t.board.piece_map() == target.piece_map()


def test_unsure_limit_is_a_shared_constant():
    assert C.MAX_UNSURE >= 1


# ---- moves starting under a hint arrow must not be missed (found by the end-to-end test)
ARROW_SQUARES = {chess.F2, chess.G2, chess.G3, chess.F1, chess.C3}


def test_move_from_an_arrow_covered_square_is_not_missed():
    b, t = chess.Board(), GameTracker()
    b.push_san("f4")
    ev = t.update(to_grid(b), ignore=ARROW_SQUARES)
    assert ev and ev["type"] == "move"
    assert t.board.piece_map() == b.piece_map()


def test_garbled_arrow_squares_are_still_ignored():
    t = GameTracker()
    grid = to_grid(chess.Board())
    grid[6][5] = "q"                                  # an arrow smeared over f2 looks like a queen
    assert t.update(grid, ignore=ARROW_SQUARES) is None
    assert t.board.fen() == chess.Board().fen()


def test_hard_resync_refuses_an_impossible_position_and_keeps_the_old_game():
    t = GameTracker()
    t.board.push_san("e4")
    t.history = ["e4"]
    grid = to_grid(chess.Board("4k3/8/8/8/8/8/PPPPPPPP/QQQ1K3 w - - 0 1"))    # 8 pawns + 3 queens: a misread
    assert t.hard_resync(grid, turn=chess.WHITE) is None
    assert t.history == ["e4"] and "Can't read the position" in t.status


# ---- premoves and cancelled moves
def play(t, board, *sans):
    for s in sans:
        board.push_san(s)
        t.update(to_grid(board))


def premove_board(board, san):
    """What a site shows for a premove: the side that is NOT to move has already moved its piece."""
    b = board.copy()
    b.turn = not b.turn
    b.push_san(san)
    return b


def test_a_premove_on_screen_is_not_committed_and_not_resynced():
    b, t = chess.Board(), GameTracker()
    play(t, b, "e4")                                   # black to move
    fen = t.board.fen()
    grid = to_grid(premove_board(b, "d4"))             # white premoves d4 before black has replied
    for _ in range(C.RESYNC_AFTER + 10):               # ...and it stays up for much longer than the re-sync delay
        assert t.update(grid) is None
    assert t.board.fen() == fen and "Premove" in t.status and t.history == ["e4"]


def test_premove_that_executes_with_the_opponents_reply_is_tracked_as_two_moves():
    b, t = chess.Board(), GameTracker()
    play(t, b, "e4")
    t.update(to_grid(premove_board(b, "d4")))
    b.push_san("e5")
    b.push_san("d4")                                   # black replied and the premove went through
    ev = t.update(to_grid(b))
    assert ev and ev["type"] == "move" and t.board.piece_map() == b.piece_map()
    assert t.history == ["e4", "e5", "d4"]


def test_premove_that_is_cancelled_leaves_the_tracker_untouched():
    b, t = chess.Board(), GameTracker()
    play(t, b, "e4")
    t.update(to_grid(premove_board(b, "d4")))
    assert t.update(to_grid(b)) is None                # the site dropped the premove: screen is back to normal
    assert t.board.fen() == b.fen() and t.history == ["e4"]
    play(t, b, "e5")                                   # and play simply carries on
    assert t.board.piece_map() == b.piece_map()


def test_a_tracked_move_that_disappears_is_taken_back():
    b, t = chess.Board(), GameTracker()
    play(t, b, "e4", "e5", "Nf3", "Nc6")
    before, fen_before = b.copy(), t.board.fen()
    play(t, b, "Bb5")
    assert t.board.piece_map() == b.piece_map()
    ev = t.update(to_grid(before))                     # the move vanishes (takeback / cancelled)
    assert ev == {"type": "undo", "k": 1}
    assert t.board.fen() == fen_before and t.history == ["e4", "e5", "Nf3", "Nc6"]
    play(t, before, "Bc4")                             # and the game continues from the restored position
    assert t.board.piece_map() == before.piece_map()


def test_two_plies_can_be_taken_back_and_castling_rights_survive():
    b, t = chess.Board(), GameTracker()
    play(t, b, "e4", "e5", "Nf3", "Nc6")
    before = b.copy()
    play(t, b, "Bb5", "a6")
    assert t.update(to_grid(before)) == {"type": "undo", "k": 2}
    assert t.board.has_castling_rights(chess.WHITE) and t.board.piece_map() == before.piece_map()


def test_wrong_turn_is_still_corrected_when_the_tracker_had_to_guess():
    b = chess.Board()
    b.push_san("e4")
    t = GameTracker()
    t.hard_resync(to_grid(b))                          # turn inferred, not certain
    t.board.turn = chess.WHITE                         # ...and suppose the guess was wrong
    t.turn_certain = False
    b.push_san("e5")
    ev = t.update(to_grid(b))
    assert ev and ev["type"] == "move" and t.board.piece_map() == b.piece_map()


# ---- castling rights inferred after a re-sync
def board_after(*sans):
    b = chess.Board()
    for s in sans:
        b.push_san(s)
    return b


def test_castling_is_inferred_from_home_squares_after_a_rescan():
    target = board_after("e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5")
    t = GameTracker()
    t.hard_resync(to_grid(target), turn=target.turn)
    assert t.board.castling_rights == chess.BB_CORNERS & (chess.BB_A1 | chess.BB_H1 | chess.BB_A8 | chess.BB_H8)
    assert chess.Move.from_uci("e1g1") in t.board.legal_moves        # White can castle kingside again
    assert "castling inferred" in t.status


def test_no_castling_is_inferred_when_the_king_or_rook_is_not_home():
    target = board_after("e4", "e5", "Ke2", "Ke7")                    # both kings walked
    t = GameTracker()
    t.hard_resync(to_grid(target), turn=target.turn)
    assert t.board.castling_rights == 0
    target = board_after("a4", "a5", "Ra3", "Ra6")                    # a-rooks left their corners
    t = GameTracker()
    t.hard_resync(to_grid(target), turn=target.turn)
    assert not t.board.has_queenside_castling_rights(chess.WHITE) and not t.board.has_queenside_castling_rights(chess.BLACK)
    assert t.board.has_kingside_castling_rights(chess.WHITE) and t.board.has_kingside_castling_rights(chess.BLACK)


def test_rights_lost_in_a_really_tracked_game_are_never_given_back():
    b, t = chess.Board(), GameTracker()
    for s in ("e4", "e5", "Ke2", "Ke7", "Ke1", "Ke8"):                # both kings back home, but castling is gone for good
        b.push_san(s)
        t.update(to_grid(b))
    assert t.board.castling_rights == 0
    t.hard_resync(to_grid(b), turn=b.turn)
    assert t.board.castling_rights == 0


def test_castling_inference_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(C, "RESYNC_ASSUME_CASTLING", False)
    target = board_after("e4", "e5", "Nf3", "Nc6")
    t = GameTracker()
    t.hard_resync(to_grid(target), turn=target.turn)
    assert t.board.castling_rights == 0 and "unknown" in t.status


def test_a_legal_move_that_recreates_an_earlier_arrangement_is_a_move_not_an_undo():
    b, t = chess.Board(), GameTracker()
    for s in ("e4", "e5", "Ke2", "Ke7", "Ke1", "Ke8"):     # after Ke8 the pieces equal the position 4 plies earlier
        b.push_san(s)
        ev = t.update(to_grid(b))
        assert ev and ev["type"] == "move", (s, ev)
    assert t.history == ["e4", "e5", "Ke2", "Ke7", "Ke1", "Ke8"]
    b2, t2 = chess.Board(), GameTracker()
    for s in ("Nf3", "Nf6", "Ng1", "Ng8"):                  # the classic: back to the start position
        b2.push_san(s)
        t2.update(to_grid(b2))
    assert len(t2.history) == 4 or t2.board.fen() == chess.Board().fen()
