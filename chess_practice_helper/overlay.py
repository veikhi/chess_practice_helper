"""Qt widgets: click-through on-board overlay, companion board, region selector.

Markers are (chess.Move, label) pairs. On the real board the overlay draws square frames plus arrow *bodies* that stop
short of the from/to squares, so the pieces being scanned stay clean; covered_squares() tells the tracker which
in-between squares to ignore. Arrow geometry is shared by drawing and by covered_squares(), so what the tracker ignores
is exactly what was painted:
  * knight moves are drawn as an L (two legs) so they don't cut diagonally across the neighbouring pieces,
  * arrows that leave the same square in the same direction (e.g. Maia suggesting Qd1-d3 and Qd1-d5) are fanned out
    sideways into parallel lanes instead of lying on top of each other.
The overlay window also carries the slim eval bar, outside the board area, so it is never scanned.
"""
import math
import sys

import chess
from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

import config as C
import evalfmt
import theme

TRIM = 0.66          # arrow body starts/ends this many squares from the centres, i.e. outside the from/to squares
FRAME_PX = 3.0
LANE = 0.17          # sideways distance between parallel arrows that leave the same square in the same direction
BAR_W = 28           # eval bar width (px)
RH, WT = QPainter.RenderHint, Qt.WindowType


def _xy(sq, wb):
    f, r = chess.square_file(sq), chess.square_rank(sq)
    return (f + .5, 7 - r + .5) if wb else (7 - f + .5, r + .5)


def _is_knight(move):
    d = (abs(chess.square_file(move.to_square) - chess.square_file(move.from_square)),
         abs(chess.square_rank(move.to_square) - chess.square_rank(move.from_square)))
    return d in ((1, 2), (2, 1))


def _trim_poly(pts, a, b):
    """Shorten a polyline by a at its start and b at its end (along the first/last leg); None if too little is left."""
    pts = [list(q) for q in pts]
    (x0, y0), (x1, y1) = pts[0], pts[1]
    l = math.hypot(x1 - x0, y1 - y0)
    if l - a < 0.2:
        return None
    pts[0] = [x0 + (x1 - x0) / l * a, y0 + (y1 - y0) / l * a]
    (x0, y0), (x1, y1) = pts[-2], pts[-1]
    l = math.hypot(x1 - x0, y1 - y0)
    if l - b < (0.25 if len(pts) == 2 else 0.2):
        return None
    pts[-1] = [x1 - (x1 - x0) / l * b, y1 - (y1 - y0) / l * b]
    return pts


def arrow_paths(markers, wb, trim=TRIM):
    """[(label, [(x, y), ...])] one polyline per marker, in board units, trimmed and fanned out."""
    return [(lab, pts) for _, lab, pts in _arrows(markers, wb, trim)]


def _arrows(markers, wb, trim):
    """[(move, label, polyline)] - arrow_paths() plus the move each polyline belongs to."""
    out = []
    for mv, lab in markers:
        (x1, y1), (x2, y2) = _xy(mv.from_square, wb), _xy(mv.to_square, wb)
        if _is_knight(mv):                                       # L-shape: the long leg first, then the short one
            elbow = (x1, y2) if abs(y2 - y1) > abs(x2 - x1) else (x2, y1)
            pts = [(x1, y1), elbow, (x2, y2)]
        else:
            pts = [(x1, y1), (x2, y2)]
        pts = _trim_poly(pts, trim, trim) if trim else [list(q) for q in pts]
        if pts is not None:
            out.append((mv, lab, pts))
    groups = {}
    for i, (mv, lab, pts) in enumerate(out):                     # same origin + (almost) same heading -> parallel lanes
        ang = round(math.atan2(pts[1][1] - pts[0][1], pts[1][0] - pts[0][0]) / math.radians(15))
        groups.setdefault((mv.from_square, ang), []).append(i)
    for idx in groups.values():
        if len(idx) < 2:
            continue
        for k, i in enumerate(idx):
            pts = out[i][2]
            dx, dy = pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]
            l = math.hypot(dx, dy) or 1.0
            off = (k - (len(idx) - 1) / 2) * LANE
            sx, sy = -dy / l * off, dx / l * off
            out[i] = (out[i][0], out[i][1], [(x + sx, y + sy) for x, y in pts])
    return out


def covered_squares(markers, wb, trim=TRIM):
    """Squares whose *interior* an arrow body paints over (the tracker ignores them). An arrow never covers its own
    from/to squares, but it may well cross another arrow's: d1-d6 runs over d4, the target of d1-d4."""
    out = set()
    for mv, _, pts in _arrows(markers, wb, trim):
        own = set()
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            L = math.hypot(bx - ax, by - ay)
            if L < 1e-6:
                continue
            px, py = -(by - ay) / L, (bx - ax) / L
            n = int(L / 0.1) + 1
            for i in range(n + 1):
                for off in (-0.25, 0, 0.25):
                    x = ax + (bx - ax) * i / n + px * off
                    y = ay + (by - ay) * i / n + py * off
                    f, r = int(x), int(y)
                    if 0 <= f < 8 and 0 <= r < 8 and x >= 0 and y >= 0:
                        own.add(chess.square(f, 7 - r) if wb else chess.square(7 - f, r))
        out |= own - {mv.from_square, mv.to_square}
    return out


def draw_markers(p, rect, markers, wb, trim=0.0, tint=False):
    s = rect.width() / 8
    p.save()
    p.setRenderHint(RH.Antialiasing)
    p.translate(rect.topLeft())
    p.scale(s, s)
    seen = set()
    for mv, lab in markers:                       # best first -> wins shared squares
        col = QColor(C.COLORS[lab])
        for sq in (mv.from_square, mv.to_square):
            if sq in seen:
                continue
            seen.add(sq)
            x, y = _xy(sq, wb)
            box = QRectF(x - .5, y - .5, 1, 1)
            if tint:
                t = QColor(col); t.setAlpha(90)
                p.fillRect(box, t)
            p.setPen(QPen(col, FRAME_PX / s))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(box.adjusted(.04, .04, -.04, -.04))
    for lab, pts in reversed(arrow_paths(markers, wb, trim)):     # best arrow on top
        col = QColor(C.COLORS[lab]); col.setAlpha(215)
        (ax, ay), (bx, by) = pts[-2], pts[-1]
        leg = math.hypot(bx - ax, by - ay)
        ux, uy = (bx - ax) / leg, (by - ay) / leg
        head = min(0.34, leg * 0.9)
        base = QPointF(bx - ux * head, by - uy * head)
        body = [QPointF(x, y) for x, y in pts[:-1]] + [base]
        p.setPen(QPen(col, 0.09, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolyline(QPolygonF(body))
        hw = head * 0.6
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawPolygon(QPolygonF([QPointF(bx, by), QPointF(base.x() - uy * hw, base.y() + ux * hw),
                                 QPointF(base.x() + uy * hw, base.y() - ux * hw)]))
    p.restore()


class OverlayWindow(QWidget):
    """Transparent, always-on-top, mouse-transparent window sitting exactly over the board (plus the eval bar just left of it)."""

    def __init__(self):
        super().__init__(None, WT.FramelessWindowHint | WT.WindowStaysOnTopHint | WT.Tool
                         | WT.WindowTransparentForInput | WT.NoDropShadowWindowHint)
        for a in (Qt.WidgetAttribute.WA_TranslucentBackground, Qt.WidgetAttribute.WA_ShowWithoutActivating,
                  Qt.WidgetAttribute.WA_TransparentForMouseEvents):
            self.setAttribute(a)
        self.markers, self.wb, self._flash = [], True, False
        self.show_bar, self.eval_state, self._geom = True, None, None

    def showEvent(self, e):
        super().showEvent(e)
        if sys.platform == "win32":     # Windows 10 2004+: keep this window out of screenshots/scans
            try:
                import ctypes
                ctypes.windll.user32.SetWindowDisplayAffinity(int(self.winId()), 0x11)
            except Exception:
                pass

    @property
    def bar(self):
        return BAR_W if self.show_bar else 0

    def place(self, x, y, w, h):
        """Put the *board* area at (x, y, w, h); the eval bar hangs off its left edge, outside the scanned region."""
        self._geom = (x, y, w, h)
        self.setGeometry(int(x) - self.bar, int(y), int(w) + self.bar, int(h))

    def set_show_bar(self, on):
        self.show_bar = bool(on)
        if self._geom:
            self.place(*self._geom)
        self.update()

    def board_rect(self):
        return QRectF(self.bar, 0, self.width() - self.bar, self.height())

    def set_markers(self, markers, wb):
        self.markers, self.wb = markers, wb
        self.update()

    def set_eval(self, state):
        """state: None or dict(cp=, tag=, kind=)."""
        self.eval_state = state
        self.update()

    def flash(self, ms=1500):
        self._flash = True
        self.update()
        QTimer.singleShot(ms, lambda: (setattr(self, "_flash", False), self.update()))

    def paintEvent(self, _):
        p = QPainter(self)
        br = self.board_rect()
        if self._flash:
            p.setPen(QPen(QColor("#ff2d95"), 4))
            p.drawRect(br.adjusted(2, 2, -2, -2))
        draw_markers(p, br, self.markers, self.wb, trim=TRIM)
        if self.show_bar and self.eval_state:
            s = self.eval_state
            theme.draw_eval_bar(p, QRectF(2, 0, BAR_W - 6, self.height()), s["cp"], self.wb, s.get("tag", ""), s.get("kind"))


class CompanionBoard(QWidget):
    """Stand-alone mirror of the tracked position with full arrows, last-move highlight, check glow and eval bar."""
    PAD = 8

    def __init__(self, theme_name="icy"):
        super().__init__(None, WT.Window | WT.WindowStaysOnTopHint)
        self.setWindowTitle("Companion board")
        self.resize(480, 440)
        self.board, self.wb, self.markers, self.last = chess.Board(), True, [], None
        self.last_move, self.eval_state, self.show_bar = None, None, True
        self.theme_name = theme_name if theme_name in theme.THEMES else "icy"
        self._ice = theme.IceBoard()

    def set_theme(self, name):
        self.theme_name = name if name in theme.THEMES else "icy"
        self.update()

    def set_show_bar(self, on):
        self.show_bar = bool(on)
        self.update()

    def set_state(self, board, wb, markers, last=None, eval_state=None, last_move=None):
        self.board, self.wb, self.markers, self.last = board, wb, markers, last
        self.eval_state, self.last_move = eval_state, last_move
        self.update()

    def board_geometry(self):
        """(ox, oy, side, bar rect) of the board inside the window."""
        bar = (BAR_W + 4) if self.show_bar else 0
        avail = QRectF(self.PAD + bar, self.PAD, self.width() - 2 * self.PAD - bar, self.height() - 2 * self.PAD)
        side = min(avail.width(), avail.height())
        ox, oy = avail.x() + (avail.width() - side) / 2, avail.y() + (avail.height() - side) / 2
        return ox, oy, side, QRectF(ox - bar, oy, BAR_W - 4, side)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(RH.Antialiasing)
        pal = theme.palette(self.theme_name)
        if pal["frame"]:
            p.fillRect(self.rect(), QColor(*pal["frame"]))
        ox, oy, side, barrect = self.board_geometry()
        s = side / 8
        if self.theme_name == "icy":
            p.drawPixmap(QPointF(ox, oy), self._ice.pixmap(side, self.wb))
        else:
            for r in range(8):
                for c in range(8):
                    p.fillRect(QRectF(ox + c * s, oy + r * s, s, s), QColor(*pal["light" if (r + c) % 2 == 0 else "dark"]))
        if self.last_move is not None:
            for sq in (self.last_move.from_square, self.last_move.to_square):
                x, y = _xy(sq, self.wb)
                p.fillRect(QRectF(ox + (x - .5) * s, oy + (y - .5) * s, s, s), QColor(*pal["last_move"]))
        if self.board.is_check():
            ksq = self.board.king(self.board.turn)
            if ksq is not None:
                x, y = _xy(ksq, self.wb)
                theme.draw_check_glow(p, QRectF(ox + (x - .5) * s, oy + (y - .5) * s, s, s))
        for sq, pc in self.board.piece_map().items():
            cx, cy = _xy(sq, self.wb)
            theme.draw_piece(p, pc.piece_type, pc.color, ox + cx * s, oy + cy * s, s, self.theme_name)
        draw_markers(p, QRectF(ox, oy, side, side), self.markers, self.wb, trim=0.0, tint=True)
        if self.last:                                  # rating badge on the last move's target square
            mv, lab = self.last
            x, y = _xy(mv.to_square, self.wb)
            p.setBrush(QColor(C.COLORS[lab]))
            p.setPen(QPen(QColor("white"), 2))
            p.drawEllipse(QPointF(ox + (x + .32) * s, oy + (y - .32) * s), s * .13, s * .13)
        if self.show_bar:
            e = self.eval_state or {"cp": 0}
            theme.draw_eval_bar(p, barrect, e["cp"], self.wb, e.get("tag", ""), e.get("kind"))


class RegionSelector(QWidget):
    """Dim the screen and let the user drag a rectangle around the board (Esc cancels)."""
    selected = Signal(QRect)
    cancelled = Signal()

    def __init__(self, screen):
        super().__init__(None, WT.FramelessWindowHint | WT.WindowStaysOnTopHint | WT.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setGeometry(screen.geometry())
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.a = self.b = None

    def showEvent(self, e):
        self.activateWindow()
        self.setFocus()

    def _sel(self):
        return QRect(self.a, self.b).normalized() if self.a and self.b else None

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, 90))
        s = self._sel()
        if s:
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            p.fillRect(s, Qt.GlobalColor.transparent)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            p.fillRect(s, QColor(0, 0, 0, 2))
            p.setPen(QPen(QColor("#ff2d95"), 2))
            p.drawRect(s)

    def mousePressEvent(self, e):
        self.a = self.b = e.position().toPoint()

    def mouseMoveEvent(self, e):
        self.b = e.position().toPoint()
        self.update()

    def mouseReleaseEvent(self, e):
        self.b = e.position().toPoint()
        s = self._sel()
        self.close()
        if s and s.width() > 40 and s.height() > 40:
            self.selected.emit(s.translated(self.geometry().topLeft()))
        else:
            self.cancelled.emit()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.close()
            self.cancelled.emit()
