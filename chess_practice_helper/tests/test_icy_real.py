"""The scanner against a REAL chess.com 'icy / glass' screenshot (tests/data/icy_glass_board.png, position after
1.c4 Nf6 2.Nc3): marble-textured squares, translucent glass pieces, cyan last-move highlights, rank numerals in the corners.

The screenshot isn't a start position, so a start-position calibration picture is assembled from its own tiles (the three
pieces that have moved are transplanted from same-coloured squares)."""
from pathlib import Path

import numpy as np
import pytest

chess = pytest.importorskip("chess")
pytest.importorskip("PySide6")
from PySide6.QtCore import Qt                        # noqa: E402
from PySide6.QtGui import QImage                         # noqa: E402
from PySide6.QtWidgets import QApplication            # noqa: E402
from scipy import ndimage                            # noqa: E402

import board_parser as B                             # noqa: E402
import config as C                                   # noqa: E402

SHOT = Path(__file__).parent / "data" / "icy_glass_board.png"
SQ = C.SQ
pytestmark = pytest.mark.skipif(not SHOT.exists(), reason="tests/data/icy_glass_board.png (a chess.com screenshot) was removed")
FEN = "rnbqkb1r/pppppppp/5n2/8/2P5/2N5/PP1PPPPP/R1BQKBNR"
TRUTH = {(7 - chess.square_rank(sq), chess.square_file(sq)): p.symbol() for sq, p in chess.Board(FEN + " w - - 0 1").piece_map().items()}


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def scale(arr, size=C.BOARD_PX):
    h, w, _ = arr.shape
    q = QImage(np.ascontiguousarray(arr).data, w, h, w * 3, QImage.Format.Format_RGB888)
    return B._to_np(q.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))


def tile(img, r, c):
    return img[r * SQ:(r + 1) * SQ, c * SQ:(c + 1) * SQ]


def piece_on(donor, host):
    t = donor.astype(np.float32)
    fg = np.abs(t - B.PieceRecognizer._background(t)).sum(2) > 45
    m = ndimage.binary_dilation(ndimage.binary_fill_holes(ndimage.binary_closing(fg)), iterations=1)
    out = host.copy()
    out[m] = donor[m]
    return out


def synthetic_start(real):
    start, out = chess.Board(), np.zeros_like(real)
    empty = sorted(rc for rc in ((r, c) for r in range(8) for c in range(8)) if rc not in TRUTH)

    def blank(r, c):
        return next(e for e in empty if (e[0] + e[1]) % 2 == (r + c) % 2)

    for r in range(8):
        for c in range(8):
            p = start.piece_at(chess.square(c, 7 - r))
            want, have = (p.symbol() if p else None), TRUTH.get((r, c))
            if want == have and (r, c) != (5, 2):
                t = tile(real, r, c)
            elif want is None:
                t = tile(real, *blank(r, c))
            elif (r, c) == (6, 2):
                t = tile(real, 4, 2)                          # c2 pawn <- c4 pawn (same square colour)
            elif (r, c) == (7, 1):
                t = piece_on(tile(real, 7, 6), tile(real, *blank(r, c)))     # b1 knight <- g1 knight
            elif (r, c) == (0, 6):
                t = piece_on(tile(real, 2, 5), tile(real, *blank(r, c)))     # g8 knight <- f6 knight
            else:
                raise AssertionError((r, c))
            out[r * SQ:(r + 1) * SQ, c * SQ:(c + 1) * SQ] = t
    return out


@pytest.fixture(scope="module")
def shot(qapp):
    src = B._to_np(QImage(str(SHOT)))
    sq = scale(src, 709)                                      # the capture was slightly non-square: make it a true square board
    return src, sq, scale(sq)


@pytest.fixture(scope="module")
def rec(shot):
    r = B.PieceRecognizer()
    ok, msg, wb = r.calibrate(synthetic_start(shot[2]))
    assert ok and wb, msg
    return r


def misreads(rec, img):
    rec.reset_cache()
    g = rec.recognize(img)
    bad = [(rc, s, g[rc[0]][rc[1]]) for rc, s in TRUTH.items() if g[rc[0]][rc[1]] != s]
    phantom = [(r, c) for r in range(8) for c in range(8) if (r, c) not in TRUTH and g[r][c]]
    wrong = [b for b in bad if b[2] is not None]
    wrong_side = [b for b in wrong if b[2].isupper() != b[1].isupper()]
    return bad, wrong, wrong_side, phantom


def test_calibrates_from_a_start_position_in_this_theme(shot):
    r = B.PieceRecognizer()
    ok, msg, wb = r.calibrate(synthetic_start(shot[2]))
    assert ok and wb, msg


def test_reads_every_piece_of_the_real_screenshot(rec, shot):
    bad, wrong, _, phantom = misreads(rec, shot[2])
    assert not bad and not phantom, (bad, phantom)             # 32/32 pieces, no phantoms on the empty / highlighted squares


@pytest.mark.parametrize("zoom", [0.75, 1.25, 1.6])
def test_reads_it_at_other_window_sizes(rec, shot, zoom):
    bad, wrong, wrong_side, phantom = misreads(rec, scale(scale(shot[1], int(709 * zoom))))
    assert not wrong and not phantom and len(bad) <= 1, (bad, phantom)


def test_a_loose_selection_snapped_by_refine_grid_still_reads_well(rec, shot):
    sq = shot[1]
    for margin in (10, 40):
        canvas = np.zeros((709 + 2 * margin,) * 2 + (3,), np.uint8)
        canvas[:] = (28, 30, 36)
        canvas[margin:margin + 709, margin:margin + 709] = sq
        assert B.find_board(canvas, min_size=200) is None      # flat-colour auto-detect can't do textured squares...
        x, y, side = B.refine_grid(canvas)                      # ...the texture-tolerant fallback does
        assert abs(x - margin) <= 3 and abs(y - margin) <= 3 and abs(side - 709) <= 8
        crop = canvas[int(round(y)):int(round(y + side)), int(round(x)):int(round(x + side))]
        bad, wrong, wrong_side, phantom = misreads(rec, scale(crop))
        assert not wrong and not phantom and len(bad) <= 4, (bad, phantom)


@pytest.mark.parametrize("dx,dy,ds", [(2, 0, 0), (0, 3, 0), (4, 4, 0), (0, 0, 6), (3, 3, 6), (-3, -3, -6)])
def test_misaligned_crops_never_swap_a_pieces_side(rec, shot, dx, dy, ds):
    """When the crop is a few pixels off, pieces may become unreadable but must not turn into the other colour."""
    m = 20
    canvas = np.zeros((709 + 2 * m + 40,) * 2 + (3,), np.uint8)
    canvas[:] = (28, 30, 36)
    canvas[m:m + 709, m:m + 709] = shot[1]
    bad, wrong, wrong_side, phantom = misreads(rec, scale(canvas[m + dy:m + dy + 709 + ds, m + dx:m + dx + 709 + ds]))
    assert not wrong_side, wrong_side
