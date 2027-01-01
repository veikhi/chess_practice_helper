"""Position sanity checks shared by the tracker and the engine layer."""
import chess

START_COUNT = {chess.QUEEN: 1, chess.ROOK: 2, chess.BISHOP: 2, chess.KNIGHT: 2}


def plausible(board):
    """python-chess's is_valid() plus promotion arithmetic: every piece beyond the starting set must have come
    from a promoted pawn, so (extra pieces) <= (missing pawns) for each side. Stockfish refuses to load
    anything else ("Unsupported position. Too many pieces for WHITE") and exits, so such a position - which in
    practice means a misread piece, e.g. a pawn seen as a queen - must never reach the engine."""
    if not board.is_valid():
        return False
    for color in (chess.WHITE, chess.BLACK):
        extra = sum(max(0, len(board.pieces(pt, color)) - n) for pt, n in START_COUNT.items())
        if extra > 8 - len(board.pieces(chess.PAWN, color)):
            return False
    return True
