"""The icy / classic themes: rendering checks, and the scanner reading the rendered icy theme."""
import random

import numpy as np
import pytest

chess = pytest.importorskip("chess")
pytest.importorskip("PySide6")
from PySide6.QtCore import QRectF, Qt                              # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter                # noqa: E402
from PySide6.QtWidgets import QApplication                         # noqa: E402

import board_parser as B                                           # noqa: E402
import config as C                                                 # noqa: E402
import evalfmt                                                     # noqa: E402
import overlay as O                                                # noqa: E402
import theme                                                       # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def rgb(img, x, y):
    c = QColor(img.pixel(int(x), int(y)))
    return c.red(), c.green(), c.blue()


def close(a, b, tol):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


# ---------------------------------------------------------------- rendering
def test_icy_board_uses_the_palette_and_is_textured_not_flat(qapp):
    pm = theme.IceBoard().pixmap(640, True)
    img = pm.toImage()
    s = 80
    light = [rgb(img, c * s + 40, r * s + 50) for r in range(8) for c in range(8) if (r + c) % 2 == 0]
    dark = [rgb(img, c * s + 40, r * s + 50) for r in range(8) for c in range(8) if (r + c) % 2 == 1]
    assert close(tuple(np.mean(light, 0)), theme.ICE["light"], 14) and close(tuple(np.mean(dark, 0)), theme.ICE["dark"], 14)
    patch = np.array([[rgb(img, 170 + i, 10 + j) for i in range(0, 60, 3)] for j in range(0, 60, 3)], float)
    assert patch.reshape(-1, 3).std(0).min() > 0.8                 # marble grain, not a flat fill


def test_icy_board_squares_differ_from_each_other(qapp):
    img = theme.IceBoard().pixmap(640, True).toImage()
    a = [rgb(img, 5 * 80 + 40, 40), rgb(img, 40, 5 * 80 + 40)]        # two light squares sampled at the same offset
    tiles = {tuple(np.asarray([rgb(img, c * 80 + 20 + i, r * 80 + 20 + j) for i in range(0, 40, 8) for j in range(0, 40, 8)]).ravel()[:12])
             for r in range(8) for c in range(8) if (r + c) % 2 == 0}
    assert len(tiles) >= 3                                         # several texture variants, not one stamped tile


@pytest.mark.parametrize("wb", [True, False])
def test_eval_bar_fill_matches_the_evaluation_and_orientation(qapp, wb):
    img = QImage(30, 400, QImage.Format.Format_RGB32)
    img.fill(0)
    p = QPainter(img)
    theme.draw_eval_bar(p, QRectF(2, 0, 26, 400), 300, wb)
    p.end()
    light = sum(1 for y in range(400) if sum(rgb(img, 5, y)) > 600)
    assert light / 400 == pytest.approx(evalfmt.white_share(300), abs=0.03)
    top_is_light = sum(rgb(img, 5, 40)) > 600
    assert top_is_light == (not wb)                                 # White's share sits at White's end of the board


def test_a_forced_mate_fills_the_bar_and_the_chip_is_drawn(qapp):
    img = QImage(30, 400, QImage.Format.Format_RGB32)
    img.fill(0)
    p = QPainter(img)
    theme.draw_eval_bar(p, QRectF(2, 0, 26, 400), -9997, True, "??", "blunder")
    p.end()
    assert all(sum(rgb(img, 5, y)) < 400 for y in range(120, 280))            # Black mates: the middle is all dark
    chip = [rgb(img, 15, y) for y in range(360, 400)]
    assert any(close(c, (224, 49, 45), 30) for c in chip)                      # the red blunder chip sits at the end opposite the leader


def make_companion(theme_name, board, wb=True, last=None, bar=False, markers=()):
    w = O.CompanionBoard(theme_name)
    w.resize(560, 520)
    w.set_show_bar(bar)
    w.set_state(board, wb, list(markers), last_move=last)
    return w


def test_last_move_highlight_and_check_glow_are_painted(qapp):
    b = chess.Board("4k3/8/8/8/8/8/4q3/4K3 w - - 0 1")               # white king in check? (queen e2 attacks e1)
    assert b.is_check()
    w = make_companion("icy", b, True, last=chess.Move.from_uci("e7e2"))
    img = w.grab().toImage()
    ox, oy, side, _ = w.board_geometry()
    s = side / 8
    def px(sq, fx=0.12, fy=0.12):
        x, y = O._xy(chess.parse_square(sq), True)
        return rgb(img, ox + (x - .5 + fx) * s, oy + (y - .5 + fy) * s)
    r, g, bl = px("e1", 0.1, 0.5)                                       # beside the king (the glow, not the piece)
    assert r > bl + 20                                                  # red glow behind the king in check
    assert px("e2")[2] > px("e2")[0]                                    # cyan-ish last-move tint (more blue than red)
    quiet = make_companion("icy", chess.Board("4k3/8/8/8/8/8/8/4K3 w - - 0 1"), True).grab().toImage()
    qr, _, qb = rgb(quiet, ox + 4.1 * s, oy + 7.5 * s)
    assert qr <= qb + 5                                                 # no glow without check


def test_classic_theme_is_flat_and_plain(qapp):
    w = make_companion("classic", chess.Board("4k3/8/8/8/8/8/8/4K3 w - - 0 1"))
    img = w.grab().toImage()
    ox, oy, side, _ = w.board_geometry()
    s = side / 8
    assert close(rgb(img, ox + 0.1 * s, oy + 0.1 * s), theme.CLASSIC["light"], 2)          # a8 is light and flat
    assert close(rgb(img, ox + 1.1 * s, oy + 0.1 * s), theme.CLASSIC["dark"], 2)


def test_companion_reserves_room_for_the_bar_and_draws_it(qapp):
    w = make_companion("icy", chess.Board(), True, bar=True)
    w.set_state(chess.Board(), True, [], eval_state=dict(cp=500, tag="", kind=None))
    ox, oy, side, bar = w.board_geometry()
    assert bar.right() <= ox and bar.width() > 10
    img = w.grab().toImage()
    assert sum(rgb(img, bar.center().x() - 8, bar.bottom() - 20)) > 600                  # White ahead: light at the bottom
    assert sum(rgb(img, bar.center().x() - 8, bar.top() + 20)) < 400
    w.set_show_bar(False)
    assert w.board_geometry()[0] < ox


def test_overlay_places_the_bar_outside_the_board_region(qapp):
    o = O.OverlayWindow()
    o.place(300, 120, 480, 480)
    g = o.geometry()
    assert (g.x(), g.width()) == (300 - O.BAR_W, 480 + O.BAR_W) and o.board_rect().x() == O.BAR_W
    o.set_show_bar(False)
    g = o.geometry()
    assert (g.x(), g.width()) == (300, 480) and o.board_rect().x() == 0


# ---------------------------------------------------------------- the scanner reads the rendered theme
ICE = theme.IceBoard()


def render(board, wb=True, side=640, last=None):
    pm = ICE.pixmap(side, wb)
    img = QImage(side, side, QImage.Format.Format_RGB32)
    p = QPainter(img)
    p.drawPixmap(0, 0, pm)
    s = side / 8
    if last is not None:
        for sq in (last.from_square, last.to_square):
            x, y = O._xy(sq, wb)
            p.fillRect(int((x - .5) * s), int((y - .5) * s), int(s), int(s), QColor(*theme.ICE["last_move"]))
    if board.is_check():
        x, y = O._xy(board.king(board.turn), wb)
        theme.draw_check_glow(p, QRectF((x - .5) * s, (y - .5) * s, s, s))
    for sq, pc in board.piece_map().items():
        x, y = O._xy(sq, wb)
        theme.draw_piece(p, pc.piece_type, pc.color, x * s, y * s, s, "icy")
    p.end()
    return img


def grab(img, size=C.BOARD_PX):
    return B._to_np(img.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))


def grid_of(board, wb=True):
    g = [[None] * 8 for _ in range(8)]
    for sq, p in board.piece_map().items():
        f, r = chess.square_file(sq), chess.square_rank(sq)
        g[7 - r if wb else r][f if wb else 7 - f] = p.symbol()
    return g


@pytest.mark.parametrize("wb", [True, False])
def test_the_scanner_calibrates_on_and_reads_the_icy_theme(qapp, wb):
    rec = B.PieceRecognizer()
    ok, msg, got = rec.calibrate(grab(render(chess.Board(), wb)))
    assert ok and got == wb, msg
    rnd = random.Random(4 + wb)
    wrong = unread = total = 0
    for _ in range(12):
        b = chess.Board()
        for _ in range(rnd.randint(4, 70)):
            if b.is_game_over():
                break
            b.push(rnd.choice(list(b.legal_moves)))
        img = grab(render(b, wb, side=rnd.choice([480, 560, 640, 720]), last=b.peek() if b.move_stack else None))
        rec.reset_cache()
        got, truth = rec.recognize(img), grid_of(b, wb)
        for r in range(8):
            for c in range(8):
                if truth[r][c]:
                    total += 1
                    unread += got[r][c] is None
                    wrong += got[r][c] not in (truth[r][c], None)
                else:
                    wrong += got[r][c] is not None
    assert wrong == 0 and unread <= 0.02 * total, (wrong, unread, total)


def test_grid_finding_on_a_uniform_icy_board_is_precise(qapp):
    for side in (480, 720):
        for margin in (10, 40):
            base = B._to_np(render(chess.Board(), True, side))[:, :, :3]
            canvas = np.zeros((side + 2 * margin,) * 2 + (3,), np.uint8)
            canvas[:] = (28, 30, 36)
            canvas[margin:margin + side, margin:margin + side] = base
            x, y, s = B.refine_grid(canvas)
            assert abs(x - margin) <= 1.5 and abs(y - margin) <= 1.5 and abs(s - side) <= 4
