"""Position classification and think-time lookup. Runtime deps: python-chess, numpy.

The miner uses the same `classify` function, so table labels match runtime labels.
The classifier only ever sees information available BEFORE the move is played.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, fields
from functools import lru_cache

import chess

from .table import RATING_BANDS, TC_BUCKETS, ThinkTimeTable

BUCKETS = ("book", "easy", "critical", "branching", "endgame")
UNCLASSIFIED = "unclassified"
LABELS = {
    "book": "Opening book: play from memory",
    "easy": "Forced or obvious move",
    "critical": "Critical moment: calculate carefully",
    "branching": "Crossroads: several reasonable plans",
    "endgame": "Endgame technique",
    UNCLASSIFIED: "Normal position: no strong signal",
}
MATE_CP = 10_000
CLOCK_PRESSURE_SEC = 15.0

# Thresholds, in win-probability units unless noted.
BOOK_MAX_PLY = 14
GAP_DECISIVE = 0.20       # best vs second: one move stands out
GAP_SHARP = 0.10
SWING_SHARP = 0.15        # change caused by the opponent's last move
FLAT_SPREAD = 0.05        # best vs third/fourth
POLICY_OBVIOUS = 0.60
POLICY_FINDABLE = 0.40    # decisive move that players usually see
ENDGAME_MAX_POINTS = 12   # non-king material of the stronger side
_POINTS = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5,
           chess.QUEEN: 9, chess.KING: 100}

# Small bundled opening-transition set; extend with --book FILE (one SAN line per row).
BOOK_LINES = (
    "e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7 Re1 b5 Bb3 d6",
    "e4 e5 Nf3 Nc6 Bc4 Bc5 c3 Nf6 d3 d6 O-O O-O",
    "e4 e5 Nf3 Nc6 Bc4 Nf6 d3 Be7 O-O O-O",
    "e4 e5 Nf3 Nc6 d4 exd4 Nxd4 Nf6 Nxc6 bxc6",
    "e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 a6",
    "e4 c5 Nf3 Nc6 d4 cxd4 Nxd4 Nf6 Nc3 e5",
    "e4 c5 Nf3 e6 d4 cxd4 Nxd4 a6",
    "e4 e6 d4 d5 Nc3 Nf6 Bg5 Be7",
    "e4 e6 d4 d5 e5 c5 c3 Nc6 Nf3 Qb6",
    "e4 c6 d4 d5 Nc3 dxe4 Nxe4 Bf5 Ng3 Bg6",
    "e4 c6 d4 d5 e5 Bf5 Nf3 e6",
    "e4 d5 exd5 Qxd5 Nc3 Qa5 d4 Nf6",
    "d4 d5 c4 e6 Nc3 Nf6 Bg5 Be7 e3 O-O Nf3",
    "d4 d5 c4 c6 Nf3 Nf6 Nc3 dxc4 a4 Bf5",
    "d4 d5 Bf4 Nf6 e3 c5 c3 Nc6 Nd2 e6",
    "d4 Nf6 c4 g6 Nc3 Bg7 e4 d6 Nf3 O-O Be2 e5",
    "d4 Nf6 c4 e6 Nc3 Bb4 e3 O-O Bd3 d5",
    "c4 e5 Nc3 Nf6 Nf3 Nc6 g3 d5",
    "Nf3 d5 g3 Nf6 Bg2 e6 O-O Be7",
)


def build_book(lines) -> frozenset[str]:
    positions = set()
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        board = chess.Board()
        positions.add(board.epd())
        for san in line.split():
            board.push_san(san)
            positions.add(board.epd())
    return frozenset(positions)


@lru_cache(maxsize=1)
def default_book() -> frozenset[str]:
    return build_book(BOOK_LINES)


def win_prob(cp: float | None = None, mate: int | None = None) -> float:
    """Side-to-move win probability (Lichess logistic fit).

    `mate` > 0: side to move mates. `mate` <= 0: side to move gets mated
    (0 means already mated).
    """
    if mate is not None:
        return 1.0 if mate > 0 else 0.0
    if cp is None:
        raise ValueError("need cp or mate")
    x = max(-MATE_CP, min(MATE_CP, float(cp)))
    return 1.0 / (1.0 + math.exp(-0.00368208 * x))


def parse_time_control(text: str) -> tuple[float, float]:
    base, _, inc = text.partition("+")
    return float(base), float(inc or 0)


def tc_bucket(base: float, inc: float) -> str:
    """Lichess speed categories (ultrabullet is folded into bullet)."""
    total = base + 40 * inc
    if total < 179:
        return "bullet"
    if total < 479:
        return "blitz"
    return "rapid" if total < 1499 else "classical"


def rating_band(rating: float) -> str:
    if rating >= 1800:
        return "1800+"
    low = max(1000, int(rating) // 200 * 200)
    return f"{low}-{low + 200}"


@dataclass
class EstimateRequest:
    """All engine numbers are from the side-to-move's point of view."""
    fen: str | None = None
    moves: list[str] | None = None          # UCI history from `fen` or the start position
    legal_moves: list[str] | None = None    # used when no fen/moves are available
    candidates: list[dict] | None = None    # [{"move": "e2e4", "cp": 30} | {"mate": 3}]
    policy: dict[str, float] | None = None  # {"e2e4": 0.42}
    eval_cp: float | None = None            # current eval, if there are no candidates
    prev_eval_cp: float | None = None       # eval before the opponent's last move
    last_capture_square: str | None = None  # where the opponent just captured
    ply: int | None = None                  # 1-based ply of the move to be played
    rating: float | None = None
    rating_band: str | None = None
    time_control: str | None = None         # "180+2"
    base_sec: float | None = None
    increment_sec: float | None = None
    time_control_bucket: str | None = None
    remaining_clock_sec: float | None = None

    @classmethod
    def from_dict(cls, data: dict) -> "EstimateRequest":
        if not isinstance(data, dict):
            raise ValueError("request must be a JSON object")
        unknown = set(data) - {f.name for f in fields(cls)}
        if unknown:
            raise ValueError(f"unknown request field(s): {', '.join(sorted(unknown))}")
        return cls(**data)


@dataclass
class ThinkEstimate:
    bucket: str
    label: str
    pct_range: tuple[float, float]
    median_pct: float
    sec_range: tuple[float, float] | None
    context_tags: list[str]
    confidence: float
    fallback_used: str | None
    samples: int
    time_control_bucket: str
    rating_band: str
    reason: str

    def to_dict(self) -> dict:
        out = {f.name: getattr(self, f.name) for f in fields(self)}
        out["pct_range"] = [round(v, 5) for v in self.pct_range]
        out["median_pct"] = round(self.median_pct, 5)
        out["sec_range"] = None if self.sec_range is None else [round(v, 1) for v in self.sec_range]
        return out


@dataclass
class Classification:
    bucket: str
    phase: str
    tension: str
    reason: str
    tags: list[str] = field(default_factory=list)


def _finite(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _position(req: EstimateRequest):
    """Return (board | None, ply | None, last_capture_square | None)."""
    board = None
    square = None
    if req.fen or req.moves is not None:
        board = chess.Board(req.fen) if req.fen else chess.Board()
        if not board.is_valid():
            raise ValueError("fen is not a legal chess position")
        for uci in req.moves or ():
            move = board.parse_uci(uci)
            square = move.to_square if board.is_capture(move) else None
            board.push(move)
    if req.last_capture_square:
        square = chess.parse_square(req.last_capture_square)
    ply = req.ply
    if ply is None and board is not None:
        # A FEN without move counters says nothing about the ply.
        if req.moves is not None or len((req.fen or "").split()) >= 6:
            ply = 2 * (board.fullmove_number - 1) + (1 if board.turn else 2)
    return board, ply, square


def is_endgame(board: chess.Board) -> bool:
    if not (board.knights | board.bishops | board.queens):
        return True  # pawn and rook(+pawn) endings
    return all(sum(_POINTS[t] * len(board.pieces(t, color))
                   for t in range(chess.PAWN, chess.KING)) <= ENDGAME_MAX_POINTS
               for color in chess.COLORS)


def _hanging_piece(board: chess.Board) -> bool:
    """A non-pawn piece that is undefended or attacked by something cheaper."""
    targets = board.occupied & ~board.pawns & ~board.kings
    for square in chess.scan_forward(targets):
        color = board.color_at(square)
        attackers = board.attackers_mask(not color, square)
        if not attackers:
            continue
        if not board.attackers_mask(color, square):
            return True
        value = _POINTS[board.piece_type_at(square)]
        if any(_POINTS[board.piece_type_at(a)] < value for a in chess.scan_forward(attackers)):
            return True
    return False


def _tension(board: chess.Board, legal: list[chess.Move]) -> str:
    captures = sum(board.is_capture(m) for m in legal)
    checks = sum(board.gives_check(m) for m in legal)
    signals = board.is_check() + (captures >= 3) + (checks >= 2)
    if _hanging_piece(board) or signals >= 2:
        return "high"
    return "medium" if captures or checks else "low"


def _candidate_probs(candidates) -> list[tuple[float, str]]:
    scored = []
    for c in candidates or ():
        cp, mate = c.get("cp"), c.get("mate")
        if cp is not None:
            cp = _finite(cp, "candidate cp")
        if mate is not None:
            mate = int(_finite(mate, "candidate mate"))
        scored.append((win_prob(cp, mate), str(c.get("move", ""))))
    return sorted(scored, key=lambda item: -item[0])


def classify(req: EstimateRequest, book: frozenset[str] | None = None) -> Classification:
    board, ply, capture_square = _position(req)
    legal = list(board.legal_moves) if board is not None else None
    if legal is not None:
        n_legal = len(legal)
        legal_uci = {m.uci() for m in legal}
    elif req.legal_moves is not None:
        legal_uci = set(req.legal_moves)
        n_legal = len(legal_uci)
    else:
        raise ValueError("provide fen, moves or legal_moves")
    if n_legal == 0:
        raise ValueError("no legal moves: the game is over")

    policy = {}
    for move, p in (req.policy or {}).items():
        p = _finite(p, "policy probability")
        if not 0 <= p <= 1:
            raise ValueError("policy probabilities must be between 0 and 1")
        if move in legal_uci:
            policy[move] = p
    if sum(policy.values()) > 1.001:
        raise ValueError("policy probabilities sum to more than 1")
    top_move = max(policy, key=policy.get) if policy else None
    top_p = policy.get(top_move, 0.0)

    cands = _candidate_probs(req.candidates)
    cands = [c for c in cands if not c[1] or c[1] in legal_uci]
    gap = cands[0][0] - cands[1][0] if len(cands) >= 2 else None
    spread = cands[0][0] - cands[min(3, len(cands) - 1)][0] if len(cands) >= 3 else None

    now = cands[0][0] if cands else (
        None if req.eval_cp is None else win_prob(_finite(req.eval_cp, "eval_cp")))
    swing = None
    if now is not None and req.prev_eval_cp is not None:
        swing = abs(now - win_prob(_finite(req.prev_eval_cp, "prev_eval_cp")))

    tension = _tension(board, legal) if board is not None else "unknown"
    endgame = board is not None and is_endgame(board)
    phase = "endgame" if endgame else (
        "unknown" if ply is None else "opening" if ply <= 20 else "middlegame")

    tags = []
    if board is not None and board.is_check():
        tags.append("in_check")
    tags.append("engine_lines" if cands else "no_engine_lines")
    tags.append("human_policy" if policy else "no_human_policy")

    recaptures = [m for m in legal or () if m.to_square == capture_square
                  and board.is_capture(m)] if capture_square is not None else []

    def result(bucket: str, reason: str) -> Classification:
        return Classification(bucket, phase, tension, reason, tags)

    if n_legal <= 2:
        return result("easy", f"only {n_legal} legal move(s)")
    if board is not None and ply is not None and ply <= BOOK_MAX_PLY:
        if board.epd() in (default_book() if book is None else book):
            return result("book", "position is in the opening set")
        if top_p > POLICY_OBVIOUS:
            return result("book", "high-consensus opening move")

    # A popular move that the engine refutes is a trap, not an easy move.
    top_wp = next((wp for wp, m in cands if m == top_move), None)
    if top_wp is not None and cands[0][0] - top_wp >= GAP_DECISIVE:
        return result("critical", "the most popular move is a serious mistake")

    if len(recaptures) == 1 and (not cands or cands[0][1] in ("", recaptures[0].uci())):
        return result("easy", "single available recapture")

    if gap is not None and gap >= GAP_DECISIVE:
        best = cands[0][1]
        if policy:
            obvious = policy.get(best, 0.0) >= POLICY_FINDABLE
        else:
            obvious = any(m.uci() == best and (board.is_capture(m) or board.is_check())
                          for m in legal or ())
        if obvious:
            return result("easy", "one clearly best move that is easy to see")
        return result("critical", "one move is far better than the rest and not obvious")

    if swing is not None and swing >= SWING_SHARP:
        return result("critical", "the evaluation just swung sharply")
    if gap is not None and gap >= GAP_SHARP:
        return result("critical", "the choice of move matters a lot")
    if top_p > POLICY_OBVIOUS:
        return result("easy", "strong human consensus")

    flat = spread is not None and spread <= FLAT_SPREAD
    if tension == "high" and not flat:
        return result("critical", "tactical tension on the board")
    if endgame:
        return result("endgame", "low material")

    entropy_high = False
    if len(policy) >= 3:
        total = sum(policy.values())
        if total >= 0.5:
            h = -sum(p / total * math.log(p / total) for p in policy.values() if p)
            entropy_high = top_p < 0.35 and h / math.log(len(policy)) >= 0.75
    if (flat and (entropy_high or not policy)) or (spread is None and entropy_high):
        return result("branching", "several moves are about equally attractive")
    tags.append("default_bucket")
    return result(UNCLASSIFIED, "no rule matched")


def estimate_think_time(request: EstimateRequest, table: ThinkTimeTable,
                        book: frozenset[str] | None = None) -> ThinkEstimate:
    base, inc = request.base_sec, request.increment_sec
    if request.time_control:
        base, inc = parse_time_control(request.time_control)
    assumed = []
    tc = request.time_control_bucket
    if tc is None:
        if base is None:
            tc, _ = "blitz", assumed.append("assumed_time_control")
        else:
            tc = tc_bucket(_finite(base, "base_sec"), _finite(inc or 0, "increment_sec"))
    band = request.rating_band
    if band is None:
        if request.rating is None:
            band, _ = "1400-1600", assumed.append("assumed_rating_band")
        else:
            band = rating_band(_finite(request.rating, "rating"))
    if tc not in TC_BUCKETS or band not in RATING_BANDS:
        raise ValueError("unknown time_control_bucket or rating_band")
    remaining = request.remaining_clock_sec
    if remaining is not None:
        remaining = _finite(remaining, "remaining_clock_sec")
        if remaining < 0:
            raise ValueError("remaining_clock_sec must be >= 0")

    info = classify(request, book)
    pressure = remaining is not None and remaining < CLOCK_PRESSURE_SEC
    row, level, index = table.lookup(
        tc, band, info.phase, "clock_pressure" if pressure else info.bucket)

    tags = [f"phase:{info.phase}", f"tension:{info.tension}", *info.tags, *assumed]
    if pressure:
        tags.append("clock_pressure")

    sec_range = None
    if remaining is not None:
        increment = _finite(inc or 0, "increment_sec")
        low, high = (min(row[k] * remaining, remaining) for k in ("p25", "p75"))
        if pressure:  # never advise burning more than the increment or half the clock
            high = min(high, max(increment, remaining * 0.5))
        sec_range = (min(low, high), high)

    confidence = 0.2 if level == "builtin_prior" else max(0.3, 0.9 - 0.08 * index)
    if "no_engine_lines" in info.tags:
        confidence *= 0.85
    if "no_human_policy" in info.tags:
        confidence *= 0.85
    if info.bucket == UNCLASSIFIED or assumed:
        confidence *= 0.8

    return ThinkEstimate(
        bucket=info.bucket, label=LABELS[info.bucket], pct_range=(row["p25"], row["p75"]),
        median_pct=row["p50"], sec_range=sec_range, context_tags=tags,
        confidence=round(confidence, 2), fallback_used=None if level == "exact" else level,
        samples=row["n"], time_control_bucket=tc, rating_band=band, reason=info.reason)
