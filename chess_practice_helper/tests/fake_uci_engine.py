"""Tiny fake UCI engine for tests (needs python-chess). It plays no chess: it just answers `go` with the
legal moves in a fixed order, which is enough to exercise EngineManager.

Failure injection via environment variables:
  FAKE_CRASH_MARKER=<path>   crash (abruptly, like a segfault) on the first `go` if <path> doesn't exist yet,
                             creating it - i.e. a one-off crash that a restart survives
  FAKE_POISON=<text>         crash on every `go` whose FEN contains <text> - a position that always kills it
"""
import os
import sys

import chess

board, multipv = chess.Board(), 1
OPTIONS = ("option name Threads type spin default 1 min 1 max 64\n"
           "option name Hash type spin default 16 min 1 max 4096\n"
           "option name MultiPV type spin default 1 min 1 max 256\n"
           "option name UCI_LimitStrength type check default false\n"
           "option name UCI_Elo type spin default 1320 min 1320 max 3190\n"
           "option name Skill Level type spin default 20 min 0 max 20")


def out(s):
    print(s, flush=True)


for line in sys.stdin:
    t = line.split()
    if not t:
        continue
    if t[0] == "uci":
        out("id name FakeFish\nid author tests\n" + OPTIONS + "\nuciok")
    elif t[0] == "isready":
        out("readyok")
    elif t[0] == "setoption":
        if "MultiPV" in t:
            multipv = int(t[-1])
    elif t[0] == "position":
        if t[1] == "startpos":
            board, rest = chess.Board(), t[2:]
        else:
            i = t.index("moves") if "moves" in t else len(t)
            board, rest = chess.Board(" ".join(t[2:i])), t[i:]
        for mv in rest[1:]:
            board.push_uci(mv)
    elif t[0] == "go":
        marker, poison = os.environ.get("FAKE_CRASH_MARKER"), os.environ.get("FAKE_POISON")
        if marker and not os.path.exists(marker):
            open(marker, "w").close()
            os._exit(139)
        if poison and poison in board.fen():
            os._exit(139)
        moves = list(board.legal_moves)
        if "searchmoves" in t:
            only = {m for m in t[t.index("searchmoves") + 1:] if len(m) in (4, 5)}
            moves = [m for m in moves if m.uci() in only] or moves
        if not moves:
            out("info depth 1 score mate 0")
            out("bestmove (none)")
            continue
        for i, m in enumerate(moves[:multipv]):
            out(f"info depth 2 multipv {i + 1} score cp {50 - 8 * i} nodes 100 pv {m.uci()}")
        out(f"bestmove {moves[0].uci()}")
    elif t[0] == "quit":
        break
