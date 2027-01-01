import pytest

chess = pytest.importorskip("chess")
from rules import plausible                      # noqa: E402

# Positions that python-chess calls valid but real Stockfish 18 refuses to load and exits on
# ("Unsupported position. Too many pieces for WHITE"): promoted pieces without missing pawns.
IMPOSSIBLE = [
    "1r6/1P2p2P/Q6B/6Q1/q3r1Q1/1P1PPR1P/P3P2p/K6k w - - 0 1",
    "2r3qR/1Qpr3p/2r1Pb2/2PK2P1/3QQ1Pr/k2P1B2/PprB2Br/1Q1bn1n1 w - - 0 1",
    "B2B3r/4P1R1/kPbQn1QN/1pP2PNP/5p1K/B1b5/n1r1B2n/1q3Nn1 b - - 0 1",
]


@pytest.mark.parametrize("fen", IMPOSSIBLE)
def test_impossible_positions_are_rejected(fen):
    assert chess.Board(fen).is_valid() and not plausible(chess.Board(fen))


def test_normal_and_promoted_positions_are_accepted():
    assert plausible(chess.Board())
    assert plausible(chess.Board("4k3/8/8/8/8/8/PPPPPPP1/QQ2K3 w - - 0 1"))       # one pawn promoted: 2 queens, 7 pawns
    assert plausible(chess.Board("4k3/8/8/8/8/8/PPPPP3/QQQQK3 w - - 0 1"))       # five pawns gone: 3 extra queens fine
    assert not plausible(chess.Board("4k3/8/8/8/8/8/PPPPPPPP/QQQ1K3 w - - 0 1"))  # 8 pawns and 3 queens: impossible
