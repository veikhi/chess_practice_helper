"""Human-like move model: Maia networks run by lc0.

Maia (CSSLab, "Aligning Superhuman AI with Human Behavior") is a set of networks trained on real games of
players at one rating level each. Run with a single search node, lc0 just returns the network's *policy*:
how likely a player of that rating is to choose each legal move. That is what we use for hints - the
engine (Stockfish) still judges whether those moves are actually any good.

All calls must come from one thread (the engine worker); the lc0 process is owned by this object.
"""
import collections
import re
from pathlib import Path

import chess
import chess.engine

import config as C

# lc0 "VerboseMoveStats" line, e.g.  "e2e4  (322 ) N:       0 (+ 0) (P: 22.55%) (WL: -.-----) ..."
_STAT = re.compile(r"^(\S+)\s+\(\s*\d+\s*\)\s+N:.*?\(P:\s*([\d.]+)%\)")


def _as_legal(board, uci, legal):
    """lc0 writes castling as 'king takes own rook' (e1h1, e8a8); python-chess wants the king's real move (e1g1)."""
    mv = legal.get(uci)
    if mv is not None:
        return mv
    try:
        m = chess.Move.from_uci(uci)
    except ValueError:
        return None
    king, rook = board.piece_at(m.from_square), board.piece_at(m.to_square)
    if king and rook and king.piece_type == chess.KING and rook.piece_type == chess.ROOK and king.color == rook.color:
        file = 6 if chess.square_file(m.to_square) > chess.square_file(m.from_square) else 2
        return legal.get(chess.Move(m.from_square, chess.square(file, chess.square_rank(m.from_square))).uci())
    return None


class HumanModel:
    def __init__(self, lc0_path, weights_dir):
        self.lc0, self.dir = str(lc0_path), Path(weights_dir)
        self.engine, self.level, self.name = None, None, "lc0"
        self._cache = collections.OrderedDict()

    def start(self):
        w = next((self.weights(l) for l in sorted(self._available()) ), None)
        if w is None:
            raise FileNotFoundError(f"No Maia weights in {self.dir}")
        self.engine = chess.engine.SimpleEngine.popen_uci([self.lc0, f"--weights={w}"], **C.no_window())
        self.name = self.engine.id.get("name", "lc0")

    def _available(self):
        return [int(p.name[5:9]) for p in self.dir.glob("maia-*.pb.gz") if p.name[5:9].isdigit()]

    def weights(self, level):
        return self.dir / f"maia-{level}.pb.gz"

    def set_level(self, level):
        """Load the Maia net for `level` (no-op if it already is)."""
        if level == self.level:
            return
        w = self.weights(level)
        if not w.exists():
            raise FileNotFoundError(f"Maia weights missing: {w}")
        cfg = {"WeightsFile": str(w)}
        # PolicyTemperature 1 = the raw network output, i.e. real "how often is this chosen" frequencies
        # (lc0's default 1.359 flattens them for search). One thread: a single node needs no more.
        cfg.update({k: v for k, v in {"Threads": 1, "VerboseMoveStats": True,
                                      "PolicyTemperature": "1.0"}.items() if k in self.engine.options})
        self.engine.configure(cfg)
        self.level = level
        self._cache.clear()

    def policy(self, board):
        """[(move, probability)] for every legal move, most likely first (probabilities sum to ~1)."""
        key = board.epd()
        if key in self._cache:
            return self._cache[key]
        seen = {}
        # game=<level> makes python-chess send `ucinewgame` whenever the net changes: lc0 keeps a position cache
        # that would otherwise keep serving the previous net's answers.
        with self.engine.analysis(board, chess.engine.Limit(nodes=1), game=("maia", self.level)) as analysis:
            for info in analysis:
                m = _STAT.match(info.get("string", ""))
                if m:
                    seen[m.group(1)] = float(m.group(2)) / 100
        legal = {mv.uci(): mv for mv in board.legal_moves}
        out = []
        for uci, p in seen.items():
            mv = _as_legal(board, uci, legal)
            if mv is not None:
                out.append((mv, p))
        out.sort(key=lambda t: -t[1])
        if not out:
            raise RuntimeError("lc0 returned no move probabilities (is VerboseMoveStats supported?)")
        if len(self._cache) > 32:
            self._cache.popitem(last=False)
        self._cache[key] = out
        return out

    def close(self):
        try:
            if self.engine:
                self.engine.quit()
        except Exception:
            try:
                self.engine.close()
            except Exception:
                pass
        self.engine = None
