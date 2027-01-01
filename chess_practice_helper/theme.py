"""Visual themes for the companion board: 'icy' (marble-textured ice board with glass-style pieces) and 'classic'.

Everything is drawn here from scratch - procedural textures and gradients over a font's chess glyphs - in an icy
palette; no artwork from any chess site is bundled."""
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QImage, QLinearGradient, QPainter, QPainterPath,
                           QPen, QPixmap, QRadialGradient)
from scipy import ndimage

import evalfmt

GLYPH = {1: "♟\uFE0E", 2: "♞", 3: "♝", 4: "♜", 5: "♛", 6: "♚"}
THEMES = ("icy", "classic")

ICE = dict(light=(222, 232, 240), dark=(124, 156, 180), frame=(30, 38, 50), coord_on_light=(112, 140, 162),
           coord_on_dark=(208, 222, 234), last_move=(70, 200, 232, 120), check=(235, 60, 50))
CLASSIC = dict(light=(240, 217, 181), dark=(181, 136, 99), frame=None, coord_on_light=(181, 136, 99),
               coord_on_dark=(240, 217, 181), last_move=(246, 246, 105, 110), check=(235, 60, 50))
TAG_COLOURS = {"inaccurate": "#e0b000", "mistake": "#ff8a00", "blunder": "#e0312d", "best": "#2f7bff"}


def palette(name):
    return ICE if name == "icy" else CLASSIC


# ------------------------------------------------------------------ textures
def _field(rng, n, sigma):
    f = ndimage.gaussian_filter(rng.standard_normal((n, n)), sigma, mode="wrap")
    return f / (f.std() + 1e-9)


def _tile_image(base, seed, n=192, grain=3.5, blotch=4.5, veins=5.0):
    """One marble-ish square: fine grain + soft blotches + a few faint veins, in `base` colour."""
    rng = np.random.default_rng(seed)
    f = grain * _field(rng, n, 1.2) * 0.5 + blotch * _field(rng, n, 14) + 0.6 * blotch * _field(rng, n, 40)
    v = _field(rng, n, 9)
    vein = np.exp(-(np.abs(v) / 0.16) ** 2) * veins * np.sign(_field(rng, n, 30))      # thin lines where v crosses 0
    shade = f + vein
    rgb = np.clip(np.asarray(base, np.float32)[None, None, :] + shade[..., None] * np.array([0.9, 1.0, 1.1], np.float32), 0, 255)
    img = np.ascontiguousarray(rgb.astype(np.uint8))
    return QImage(img.data, n, n, 3 * n, QImage.Format.Format_RGB888).copy()


class IceBoard:
    """Cached icy board background (squares + textures + coordinates) for a given pixel size and orientation."""
    VARIANTS = 4

    def __init__(self, name="icy"):
        self.pal = palette(name)
        self._tiles = {}
        self._cache = {}

    def _variants(self, kind):
        if kind not in self._tiles:
            seed0 = 11 if kind == "light" else 73
            self._tiles[kind] = [QPixmap.fromImage(_tile_image(self.pal[kind], seed0 + i * 17,
                                                              blotch=3.0 if kind == "light" else 5.0))
                                 for i in range(self.VARIANTS)]
        return self._tiles[kind]

    def pixmap(self, side, white_bottom):
        side = int(side)
        key = (side, white_bottom)
        if key in self._cache:
            return self._cache[key]
        pm = QPixmap(side, side)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        s = side / 8
        font = QFont()
        font.setPixelSize(max(7, int(s * 0.17)))
        font.setBold(True)
        p.setFont(font)
        for r in range(8):
            for c in range(8):
                light = (r + c) % 2 == 0
                tiles = self._variants("light" if light else "dark")
                rect = QRectF(c * s, r * s, s, s)
                p.drawPixmap(rect, tiles[((r * 73856093) ^ (c * 19349663)) >> 3 & (self.VARIANTS - 1)], QRectF(tiles[0].rect()))
                col = QColor(*self.pal["coord_on_light" if light else "coord_on_dark"])
                p.setPen(col)
                rank = 8 - r if white_bottom else r + 1
                file_ = "abcdefgh"[c if white_bottom else 7 - c]
                if c == 0:
                    p.drawText(QRectF(c * s + s * 0.06, r * s + s * 0.03, s * 0.4, s * 0.3), Qt.AlignmentFlag.AlignLeft, str(rank))
                if r == 7:
                    p.drawText(QRectF(c * s + s * 0.55, r * s + s * 0.70, s * 0.4, s * 0.3), Qt.AlignmentFlag.AlignRight, file_)
        p.end()
        if len(self._cache) > 6:
            self._cache.pop(next(iter(self._cache)))
        self._cache[key] = pm
        return pm


# ------------------------------------------------------------------ pieces
def _glyph_path(piece_type, cx, cy, s):
    font = QFont()
    font.setPixelSize(int(s * 0.82))
    fm = QFontMetricsF(font)
    g = GLYPH[piece_type]
    path = QPainterPath()
    path.addText(cx - fm.horizontalAdvance(g) / 2, cy + (fm.ascent() - fm.descent()) / 2, font, g)
    return path


def draw_piece(p, piece_type, white, cx, cy, s, theme="icy"):
    """One piece centred on (cx, cy) in a square of side s."""
    path = _glyph_path(piece_type, cx, cy, s)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    if theme != "icy":
        p.setPen(QPen(QColor("#111" if white else "#ddd"), max(1, s * .03)))
        p.setBrush(QColor("#fff" if white else "#222"))
        p.drawPath(path)
        p.restore()
        return
    b = path.boundingRect()
    # soft contact shadow
    sh = QPainterPath(path)
    sh.translate(s * 0.02, s * 0.035)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(20, 40, 60, 70))
    p.drawPath(sh)
    # glass body: vertical gradient, slightly translucent
    g = QLinearGradient(b.topLeft(), b.bottomLeft())
    if white:
        g.setColorAt(0, QColor(246, 250, 253, 238)); g.setColorAt(0.55, QColor(206, 221, 233, 235)); g.setColorAt(1, QColor(150, 176, 198, 240))
        outline = QColor(62, 82, 104)
    else:
        g.setColorAt(0, QColor(118, 136, 156, 245)); g.setColorAt(0.5, QColor(58, 74, 94, 250)); g.setColorAt(1, QColor(22, 32, 46, 252))
        outline = QColor(14, 22, 34)
    p.setBrush(QBrush(g))
    p.setPen(QPen(outline, max(1.0, s * 0.032), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawPath(path)
    # gloss: bright band over the upper part and a rim light, clipped to the piece
    p.setClipPath(path)
    gl = QLinearGradient(b.topLeft(), QPointF(b.left(), b.top() + b.height() * 0.5))
    gl.setColorAt(0, QColor(255, 255, 255, 150 if white else 85)); gl.setColorAt(1, QColor(255, 255, 255, 0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(gl))
    p.drawRect(b)
    rim = QLinearGradient(b.topLeft(), b.topRight())
    rim.setColorAt(0, QColor(255, 255, 255, 120 if white else 90)); rim.setColorAt(0.25, QColor(255, 255, 255, 0))
    p.setBrush(QBrush(rim))
    p.drawRect(b)
    p.setClipping(False)
    p.restore()


def draw_check_glow(p, rect):
    """The red radial glow behind a king in check."""
    g = QRadialGradient(rect.center(), rect.width() * 0.62)
    g.setColorAt(0, QColor(235, 60, 50, 230)); g.setColorAt(0.55, QColor(235, 60, 50, 120)); g.setColorAt(1, QColor(235, 60, 50, 0))
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(g))
    p.drawRect(rect)
    p.restore()


# ------------------------------------------------------------------ eval bar
def draw_eval_bar(p, r, cp, white_bottom, tag_text="", tag_kind=None):
    """Slim vertical bar in rect `r`: White's share, a centre line, the badge (M3 / +4.2) at the leader's end and
    the tag chip (?! ? ?? !) at the other end."""
    share = evalfmt.white_share(cp)
    text = evalfmt.badge(cp)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    clip = QPainterPath()
    clip.addRoundedRect(r, 5, 5)
    p.setClipPath(clip)
    p.fillRect(r, QColor(40, 48, 60))
    wh = r.height() * share
    wr = QRectF(r.left(), r.bottom() - wh if white_bottom else r.top(), r.width(), wh)
    p.fillRect(wr, QColor(238, 244, 248))
    p.setPen(QPen(QColor(120, 146, 168), 1))
    p.drawLine(QPointF(r.left(), r.center().y()), QPointF(r.right(), r.center().y()))
    p.setClipping(False)
    font = QFont()
    font.setBold(True)
    font.setPixelSize(max(8, min(12, int(r.width() * 0.4))))
    p.setFont(font)
    white_leads = share >= 0.5
    at_bottom = white_leads == white_bottom                   # the leader's end of the bar
    th = font.pixelSize() + 6
    band = QRectF(r.left(), r.bottom() - th - 2 if at_bottom else r.top() + 2, r.width(), th)
    p.setPen(QColor(30, 38, 50) if white_leads else QColor(235, 242, 248))
    p.drawText(band, Qt.AlignmentFlag.AlignCenter, text)
    if tag_text:
        chip = QRectF(r.left() + 1, (r.top() + 2) if at_bottom else (r.bottom() - th - 2), r.width() - 2, th)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(TAG_COLOURS.get(tag_kind, "#888")))
        p.drawRoundedRect(chip, 4, 4)
        p.setPen(QColor("white"))
        p.drawText(chip, Qt.AlignmentFlag.AlignCenter, tag_text)
    p.restore()
