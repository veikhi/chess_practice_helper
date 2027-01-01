"""Pure helpers for the eval bar: how an evaluation is turned into a badge, a bar fill and a tag."""
import math

MATE_CP = 10000            # engine_manager scores a forced mate as MATE_CP - (moves to mate)
TAGS = {"inaccurate": "?!", "mistake": "?", "blunder": "??"}


def mate_moves(cp):
    """Moves to mate if `cp` encodes a forced mate, else None."""
    return MATE_CP - abs(cp) if abs(cp) >= MATE_CP - 100 else None


def badge(cp):
    """Evaluation (centipawns, White's view) as short text: 'M3' / '-M3' (Black mates in 3) / '+4.2' / '-0.3' / '0.0'."""
    n = mate_moves(cp)
    if n is not None:
        return f"M{n}" if cp > 0 else f"-M{n}"
    v = cp / 100
    if abs(v) < 0.05:
        return "0.0"
    return f"{v:+.0f}" if abs(v) >= 10 else f"{v:+.1f}"


def white_share(cp):
    """How much of the bar White gets (0..1): the logistic win-probability curve used by Lichess; a forced mate fills it."""
    if mate_moves(cp) is not None:
        return 1.0 if cp > 0 else 0.0
    return 0.5 + 0.5 * (2 / (1 + math.exp(-0.00368208 * cp)) - 1)


def tag(rating_label=None, only_move=False):
    """-> (text, kind) for the small chip next to the badge: the quality of the move just played ('?!' '?' '??'),
    else '!' when the side to move has an only move, else ('', None)."""
    if rating_label in TAGS:
        return TAGS[rating_label], rating_label
    if only_move:
        return "!", "best"
    return "", None
