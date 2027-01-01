"""Screen capture, board auto-detection and shape-based piece recognition.

Piece recognition needs no bundled images: you calibrate once with the START position on screen and
the parser learns what every piece *shape* looks like on your site/theme. After that a piece is
identified purely by its silhouette - not by which square it stands on, what colour that square is,
or exactly where inside the square it was drawn:

  * each square's background is estimated from its corners (highlights / last-move tints don't matter),
  * the piece silhouette (outline with its inside filled) is softened and compared with the learned
    shapes, allowing a few pixels of misalignment,
  * the side (white/black) is decided separately from the piece's interior brightness,
  * a match is only accepted when it is clearly closer to one piece type than to any other, otherwise
    the square is reported as "unsure" and the tracker treats it as unknown instead of guessing.

Only numpy/scipy are needed for the numeric parts; Qt is imported lazily for capture.
"""
import math

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy import ndimage

import config as C

SQ = C.SQ
BACK = "RNBQKBNR"
TEMPLATE_VERSION = 3
_LUMA = np.array([0.299, 0.587, 0.114], np.float32)
_S8 = np.ones((3, 3), bool)
_CORNERS = ((4, 9, 4, 9), (4, 9, -9, -4), (-9, -4, 4, 9), (-9, -4, -9, -4))     # TL, TR, BL, BR sample patches
_u = np.linspace(0, 1, SQ, dtype=np.float32)
_BGW = np.stack([((1 - _u)[:, None] * (1 - _u)[None, :]), ((1 - _u)[:, None] * _u[None, :]),
                 (_u[:, None] * (1 - _u)[None, :]), (_u[:, None] * _u[None, :])])[..., None]   # bilinear weights


# ------------------------------------------------------------------ capture (Qt)
def _to_np(qimg):
    from PySide6.QtGui import QImage
    qimg = qimg.convertToFormat(QImage.Format.Format_RGB888)
    w, h, bpl = qimg.width(), qimg.height(), qimg.bytesPerLine()
    buf = np.frombuffer(qimg.constBits(), np.uint8, count=bpl * h)
    return buf.reshape(h, bpl)[:, : w * 3].reshape(h, w, 3).copy()


def grab_logical(x, y, w, h, out=None):
    """Grab a screen region given in (possibly fractional) logical Qt pixels; optionally rescale to out x out.

    The region is grabbed on whole logical pixels and then cropped to the exact fractional edges in device
    pixels, so every frame is cut identically (no int() truncation drift) on HiDPI screens too."""
    from PySide6.QtCore import QPoint, QRect, Qt
    from PySide6.QtGui import QGuiApplication
    scr = QGuiApplication.screenAt(QPoint(int(x + w / 2), int(y + h / 2))) or QGuiApplication.primaryScreen()
    g = scr.geometry()
    x0, y0 = math.floor(x), math.floor(y)
    x1, y1 = math.ceil(x + w), math.ceil(y + h)
    pm = scr.grabWindow(0, x0 - g.x(), y0 - g.y(), x1 - x0, y1 - y0)
    if pm.isNull():
        return None
    img = pm.toImage()
    k = img.width() / max(1, x1 - x0)                        # device pixels per logical pixel
    cx, cy, cw, ch = round((x - x0) * k), round((y - y0) * k), max(1, round(w * k)), max(1, round(h * k))
    if (cx, cy, cw, ch) != (0, 0, img.width(), img.height()):
        img = img.copy(QRect(cx, cy, cw, ch))
    if out:
        img = img.scaled(out, out, Qt.AspectRatioMode.IgnoreAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    return _to_np(img)


def grab_full_screen():
    """(image, pixels-per-logical-px, (screen_x, screen_y)) for the primary screen."""
    from PySide6.QtGui import QGuiApplication
    scr = QGuiApplication.primaryScreen()
    pm = scr.grabWindow(0)
    g = scr.geometry()
    if pm.isNull():
        return None, 1.0, (g.x(), g.y())
    return _to_np(pm.toImage()), pm.width() / g.width(), (g.x(), g.y())


# ------------------------------------------------------------------ board auto-detection
def _longest_run(mask):
    if not mask.any():
        return None
    d = np.diff(np.concatenate(([0], mask.astype(np.int8), [0])))
    s, e = np.where(d == 1)[0], np.where(d == -1)[0]
    i = int(np.argmax(e - s))
    return int(s[i]), int(e[i])


def _check(pk, m, a, b, min_size):
    rs = m.sum(1)
    rows = _longest_run(rs > 0.25 * rs.max())
    if not rows or rows[1] - rows[0] < min_size:
        return None
    r0, r1 = rows
    cs = m[r0:r1].sum(0)
    cols = _longest_run(cs > 0.25 * cs.max())
    if not cols:
        return None
    c0, c1 = cols
    hh, ww = r1 - r0, c1 - c0
    if ww < min_size or abs(hh - ww) > 0.05 * max(hh, ww):
        return None
    size = (hh + ww) / 2
    sq = size / 8
    hit = [0, 0]
    for r in range(8):
        for c in range(8):
            for f in (0.15, 0.85):          # sample near corners: pieces sit in the middle
                px = pk[min(int(r0 + (r + f) * sq), pk.shape[0] - 1), min(int(c0 + (c + f) * sq), pk.shape[1] - 1)]
                hit[0] += int(px == (a if (r + c) % 2 == 0 else b))
                hit[1] += int(px == (b if (r + c) % 2 == 0 else a))
    score = max(hit)
    return (c0, r0, round(size), score) if score >= 0.85 * 128 else None


def find_board(img, min_size=160):
    """Look for a flat two-colour 8x8 checkerboard. Returns (x, y, size) in image px or None.
    Needs solid square colours (textured/wood themes: use manual selection instead)."""
    h, w = img.shape[:2]
    pk = (img[..., 0].astype(np.uint32) << 16) | (img[..., 1].astype(np.uint32) << 8) | img[..., 2]
    vals, cnt = np.unique(pk, return_counts=True)
    keep = [i for i in np.argsort(cnt)[::-1][:10] if cnt[i] > 0.0005 * h * w]
    colors = [vals[i] for i in keep]
    masks = [pk == c for c in colors]
    best = None
    for i in range(len(colors)):
        for j in range(i + 1, len(colors)):
            r = _check(pk, masks[i] | masks[j], colors[i], colors[j], min_size)
            if r and (best is None or r[3] > best[3]):
                best = r
    return best[:3] if best else None


def refine_grid(img):
    """Texture-tolerant: find the 8x8 grid inside a loose crop from the periodic square edges.
    Returns (x, y, side) in image px or None. A coarse search over square sizes is followed by a fine one (0.05 px
    per square) around the best size: a coarse 0.5 px step alone leaves the board edge up to 4 px out, which is more
    than the recogniser tolerates at the far side of the board."""
    g = img.astype(np.float32) @ _LUMA
    h, w = g.shape
    profs = (np.abs(np.diff(g, axis=1)).mean(axis=0), np.abs(np.diff(g, axis=0)).mean(axis=1))
    profs = [np.convolve(p, np.ones(3) / 3, "same") for p in profs]
    profs = [p - np.median(p) for p in profs]

    def score(s, around=None):
        """-> (total score, x offset, y offset) of the best grid with square size s, or None if it doesn't fit."""
        tot, offs = 0.0, []
        for k, (prof, n) in enumerate(zip(profs, (w, h))):
            if 8 * s > n:
                return None
            lo, hi = 0, int(n - 8 * s)
            if around is not None:
                lo, hi = max(lo, around[k] - 4), min(hi, around[k] + 4)
            x0 = np.arange(lo, hi + 1)
            pos = np.clip(np.rint(x0[:, None] + s * np.arange(9)[None, :]).astype(int), 0, len(prof) - 1)
            sc = prof[pos].sum(1)
            i = int(sc.argmax())
            tot += sc[i]
            offs.append(int(x0[i]))
        return tot, offs[0], offs[1]

    best = None
    for s in np.arange(0.55 * min(w, h) / 8, max(w, h) / 8 + 0.5, 0.5):
        r = score(s)
        if r and (best is None or r[0] > best[0]):
            best = (*r, s)
    if best is None:
        return None
    _, bx, by, s0 = best
    for s in np.arange(s0 - 0.6, s0 + 0.61, 0.05):
        r = score(s, around=(bx, by))
        if r and r[0] > best[0] + 1e-6:
            best = (*r, s)
    return best[1], best[2], 8 * best[3]


def snap_region(x, y, w, h):
    """Refine a hand-drawn selection to the exact board edges (falls back to a square crop)."""
    m = int(max(w, h) * 0.06) + 4
    fallback = (x, y, min(w, h), min(w, h))
    img = grab_logical(x - m, y - m, w + 2 * m, h + 2 * m)
    if img is None:
        return fallback
    scale = img.shape[1] / (w + 2 * m)
    r = find_board(img, min_size=int(80 * scale)) or refine_grid(img)
    if not r:
        return fallback
    return (x - m + r[0] / scale, y - m + r[1] / scale, r[2] / scale, r[2] / scale)


def save_debug(img, path):
    """Write a normalised board capture to disk so alignment problems can be inspected."""
    from PySide6.QtGui import QImage
    path.parent.mkdir(parents=True, exist_ok=True)
    h, w, _ = img.shape
    QImage(np.ascontiguousarray(img).data, w, h, w * 3, QImage.Format.Format_RGB888).save(str(path))


# ------------------------------------------------------------------ piece recognition
def _dists(T, T2, F):
    """Mean-squared distance between soft silhouette F (SQxSQ) and every row of T (K x SQ*SQ), taking the best
    of all integer shifts within +-SHIFT_PX. One matrix product handles every shift: |a-b|^2 = a^2+b^2-2ab."""
    s = C.SHIFT_PX
    W = sliding_window_view(np.pad(F, s), (SQ, SQ)).reshape(-1, SQ * SQ)     # (2s+1)^2 shifted copies of F
    d = (T2[:, None] + (W * W).sum(1)[None, :] - 2.0 * (T @ W.T)) / (SQ * SQ)
    return d.min(axis=1)


class PieceRecognizer:
    def __init__(self):
        self.T = self.T2 = None       # K learned silhouettes (flattened) and their squared norms
        self.kinds = self.whites = None   # piece type letter "PNBRQK" / side of each learned silhouette
        self.learned = None               # bool per silhouette: True = picked up during play (not from calibration)
        self.lums = None                  # interior brightness each silhouette was learned with
        self.lum_thr = 0.5            # interior brightness separating white pieces from black ones (global fallback)
        self.kind_thr = self.kind_hg = None   # per piece type (P N B R Q K): that type's own threshold and half white/black gap
        self.last_unsure = set()      # occupied squares that matched no shape (glow, rings...)
        self._last = self._ref = None  # previous frame / tiles as last recognised (change detection)
        self._grid, self._unsure = None, set()

    @property
    def ready(self):
        return self.T is not None

    @staticmethod
    def _tiles(img):
        return img.reshape(8, SQ, 8, SQ, 3).swapaxes(1, 2)

    # ---- per-square analysis
    @staticmethod
    def _background(t):
        """Square background from its four corners: a smooth bilinear field (copes with gradients and
        wood grain), or one flat colour if the corners disagree (a piece/label covers one)."""
        cs = np.stack([np.median(t[a:b, c:d].reshape(-1, 3), axis=0) for a, b, c, d in _CORNERS])
        if np.abs(cs[:, None] - cs[None]).sum(2).max() > C.BG_SPREAD:
            return np.median(cs, axis=0)
        return (_BGW * cs[:, None, None, :]).sum(0)

    @classmethod
    def _analyse(cls, tile):
        """-> None if the square holds no piece, else (soft silhouette SQxSQ, interior brightness 0..1)."""
        t = tile.astype(np.float32)
        fg = np.abs(t - cls._background(t)).sum(axis=2) > C.FG_THR
        e = C.EDGE_IGNORE
        fg[:e], fg[-e:], fg[:, :e], fg[:, -e:] = False, False, False, False   # overlay frames, grid lines
        lab, n = ndimage.label(fg, structure=_S8)
        if n == 0:
            return None
        if n > 1:                                      # drop specks: coordinate labels, texture noise
            sizes = np.bincount(lab.ravel())[1:]
            fg = np.isin(lab, np.flatnonzero(sizes >= 0.25 * sizes.max()) + 1)
        sil = ndimage.binary_fill_holes(ndimage.binary_closing(fg, structure=_S8))
        ys, xs = np.flatnonzero(sil.any(1)), np.flatnonzero(sil.any(0))
        side = max(ys[-1] - ys[0], xs[-1] - xs[0]) + 1
        if sil[8:-8, 8:-8].mean() < C.OCC_THR or side < C.MIN_PIECE_FRAC * SQ:
            return None                                # empty, or only a hint dot / small marker
        core = ndimage.binary_erosion(sil, iterations=3)
        core = core if core.sum() >= 30 else sil
        lum = float(np.median((t @ _LUMA)[core])) / 255.0
        return ndimage.gaussian_filter(sil.astype(np.float32), C.BLUR_SIGMA), lum

    # ---- calibration
    def calibrate(self, img):
        """Learn piece shapes from the standard start position. -> (ok, message, white_at_bottom)

        The start position is the one moment where we know which piece is which; from then on only the
        shapes are used."""
        tiles = self._tiles(img)
        an = [[self._analyse(tiles[r, c]) for c in range(8)] for r in range(8)]
        occ = lambda r, c: an[r][c] is not None
        home = [(r, c) for r in (0, 1, 6, 7) for c in range(8)]
        missing = [rc for rc in home if not occ(*rc)]
        extra = [(r, c) for r in range(2, 6) for c in range(8) if occ(r, c)]
        if len(missing) > 2 or len(extra) > 2:
            return False, (f"Start position not recognised: {32 - len(missing)}/32 home squares show a piece and "
                           f"{len(extra)} middle squares look occupied. Make sure the region covers exactly the "
                           f"8×8 board (try Select region… again) and the pieces aren't mid-animation. "
                           f"A debug picture was saved to {C.APP_DIR / 'last_capture.png'}."), None
        lum = lambda rows: float(np.mean([an[r][c][1] for r in rows for c in range(8) if occ(r, c)]))
        top, bot = lum((0, 1)), lum((6, 7))
        if abs(top - bot) < 0.12:
            return False, "Couldn't tell White's pieces from Black's (both sides look equally bright).", None
        wb = bool(bot > top)
        feats, kinds, whites, lums = [], [], [], []
        for r, c in home:
            if not occ(r, c):
                continue
            rank, file = (7 - r, c) if wb else (r, 7 - c)
            sym = {1: "P", 6: "p", 0: BACK[file], 7: BACK[file].lower()}[rank]
            feats.append(an[r][c][0].ravel())
            kinds.append(sym.upper())
            whites.append(sym.isupper())
            lums.append(an[r][c][1])
        if set(kinds) != set("PNBRQK") or len(set(zip(kinds, whites))) != 12:
            return False, "Some piece types weren't found on the start squares – recapture with the board still.", None
        T = np.stack(feats).astype(np.float32)
        T2 = (T * T).sum(1)
        good = 0                                       # leave-one-out: does each shape's nearest neighbour agree?
        for i in range(len(kinds)):
            d = _dists(T, T2, T[i].reshape(SQ, SQ))
            d[i] = np.inf
            good += kinds[int(d.argmin())] == kinds[i]
        if good < len(kinds) - 4:
            return False, (f"The pieces on the start squares don't look consistent ({good}/{len(kinds)} agree). "
                           f"Check the region covers exactly the board, the board isn't flipped/animating, "
                           f"and no highlights or arrows are covering pieces."), None
        self.T, self.T2, self.kinds, self.whites = T, T2, np.array(kinds), np.array(whites)
        self.learned = np.zeros(len(kinds), bool)
        self.lums = np.array(lums, np.float32)
        # Brightness differs by piece type (kings/queens have little "core" and read darker than pawns), so each type
        # gets its own white/black threshold and its own measure of how far apart the two sides really are.
        kt, kh = np.zeros(6), np.zeros(6)
        for i, k in enumerate("PNBRQK"):
            lw = np.mean([l for l, kk, w in zip(lums, kinds, whites) if kk == k and w])
            lb = np.mean([l for l, kk, w in zip(lums, kinds, whites) if kk == k and not w])
            kt[i], kh[i] = (lw + lb) / 2, max(abs(lw - lb) / 2, 0.04)
        self.kind_thr, self.kind_hg = kt, kh
        self.lum_thr = (top + bot) / 2
        self.reset_cache()
        return True, f"Calibrated ({good}/{len(kinds)} piece shapes cross-checked).", wb

    def reset_cache(self):
        self._last = self._ref = None

    # ---- self-improving recognition
    def learn(self, img, truth, only=None):
        """Pick up new looks of pieces from a picture, using squares whose content is known for certain.

        truth: {(row, col): symbol} - squares where the game tracker is sure which piece stands. A square is learned
        when the scanner can't read it (check glow, selection ring, capture ring...) or reads it only roughly, and
        only if (a) no known look of that piece is already that close, (b) the piece type's learned-look budget isn't
        used up, and (c) afterwards every other certain square is still read correctly - otherwise the lesson is
        undone. `only` restricts which squares may be learned from (the rest still guard against regressions).
        Returns how many looks were added."""
        if not self.ready:
            return 0
        tiles = self._tiles(img)
        an = {rc: self._analyse(tiles[rc]) for rc in truth}
        added = 0
        for rc, sym in truth.items():
            if an[rc] is None or (only is not None and rc not in only):
                continue
            res, _, best, _ = self._match(an[rc])
            if res is not None and (res != sym or best <= C.LEARN_MIN_DIST):
                continue                                   # disagrees with the tracker, or already well known
            kind, white = sym.upper(), sym.isupper()
            if (self.learned & (self.kinds == kind) & (self.whites == white)).sum() >= C.LEARN_CAP:
                continue
            if _dists(self.T, self.T2, an[rc][0])[self.kinds == kind].min() < C.LEARN_DEDUPE:
                continue
            old = (self.T, self.T2, self.kinds, self.whites, self.learned, self.lums)
            f = an[rc][0].ravel()[None, :].astype(np.float32)
            self.T, self.T2 = np.vstack([self.T, f]), np.append(self.T2, (f * f).sum())
            self.kinds, self.whites = np.append(self.kinds, kind), np.append(self.whites, white)
            self.learned = np.append(self.learned, True)
            self.lums = np.append(self.lums, np.float32(an[rc][1]))
            ok = self._match(an[rc])[0] == sym and all(            # the new look must fix this square and break none
                a is None or (r := self._match(a)[0]) is None or r == truth[k] for k, a in an.items())
            if ok:
                added += 1
            else:
                self.T, self.T2, self.kinds, self.whites, self.learned, self.lums = old
        if added:
            self.reset_cache()                              # squares that were "unsure" get re-read with the new look
        return added

    def forget_learned(self):
        """Back to what calibration taught (e.g. after a bad lesson)."""
        if self.ready and self.learned is not None and self.learned.any():
            keep = ~self.learned
            self.T, self.T2, self.kinds, self.whites = self.T[keep], self.T2[keep], self.kinds[keep], self.whites[keep]
            self.learned = self.learned[keep]
            self.lums = self.lums[keep]
            self.reset_cache()

    # ---- recognition
    def _match(self, an):
        """(symbol or None, unsure?, best distance, runner-up-type distance) for an analysed occupied square."""
        F, lum = an
        d = _dists(self.T, self.T2, F)
        i = int(d.argmin())
        kind, best = str(self.kinds[i]), float(d[i])
        other = float(d[self.kinds != kind].min())
        if best > C.MATCH_MAX or (best > C.MATCH_SURE and best > C.MATCH_RATIO * other):
            return None, True, best, other
        # Which side? Two witnesses: the piece's brightness, and which side's learned shapes it resembles (themes whose
        # white and black pieces are drawn differently, like glass sets, make that a strong cue). They must not
        # contradict each other: a clear disagreement (typically a misaligned crop or something drawn over the piece)
        # makes the square "unsure" - a wrong side would be far worse than an unreadable square. When brightness is
        # borderline, a clear shape verdict that agrees with its lean settles it; with no clear shape it can't be decided.
        if (self.lums is not None and self.learned[i] and best <= C.MATCH_SURE
                and abs(lum - float(self.lums[i])) <= C.LEARN_LUM_TOL):
            # a look learned from a square the tracker was certain about, matched almost exactly and equally bright:
            # its colour is reliable (a check glow merges into a plain disc, so brightness is what tells kings apart)
            return (kind if self.whites[i] else kind.lower()), False, best, other
        ki = "PNBRQK".find(kind)
        if self.kind_thr is not None:
            thr, border = self.kind_thr[ki], C.LUM_FRAC * self.kind_hg[ki]
        else:                                           # templates saved by an older version
            thr, border = self.lum_thr, C.LUM_MARGIN
        white = lum > thr
        m = self.kinds == kind
        dw = d[m & self.whites].min() if (m & self.whites).any() else np.inf
        db = d[m & ~self.whites].min() if (m & ~self.whites).any() else np.inf
        clear = np.isfinite(dw) and np.isfinite(db) and abs(dw - db) >= C.SIDE_TIE
        if clear and (dw < db) != white:
            return None, True, best, other
        if not clear and abs(lum - thr) < border:
            return None, True, best, other
        return (kind if white else kind.lower()), False, best, other

    def _classify(self, tile):
        an = self._analyse(tile)
        if an is None:
            return None, False
        sym, unsure, _, _ = self._match(an)
        return sym, unsure

    def recognize(self, img):
        """8x8 grid of piece symbols. Identical frames are free; otherwise only squares whose pixels changed
        since the previous call are re-analysed."""
        if self._last is not None and np.array_equal(img, self._last):
            return [row[:] for row in self._grid]
        self._last = img
        tiles = self._tiles(img)
        if self._ref is None:
            self._ref = np.ascontiguousarray(tiles).copy()
            self._grid, self._unsure = [[None] * 8 for _ in range(8)], set()
            todo = [(r, c) for r in range(8) for c in range(8)]
        else:
            todo = [(int(r), int(c)) for r, c in zip(*np.nonzero((tiles != self._ref).any(axis=(2, 3, 4))))
                    if np.abs(tiles[r, c].astype(np.int16) - self._ref[r, c]).mean() > C.TILE_DIFF]
        for r, c in todo:
            self._ref[r, c] = tiles[r, c]
            sym, unsure = self._classify(tiles[r, c])
            self._grid[r][c] = sym
            (self._unsure.add if unsure else self._unsure.discard)((r, c))
        self.last_unsure = set(self._unsure)
        return [row[:] for row in self._grid]

    def explain(self, img):
        """Debug helper: one line per occupied square with its match quality (for tuning the thresholds in config.py)."""
        out = []
        for r, c in ((r, c) for r in range(8) for c in range(8)):
            an = self._analyse(self._tiles(img)[r, c])
            if an is not None:
                sym, unsure, best, other = self._match(an)
                out.append(f"({r},{c}) {sym or '??'}  dist={best:.4f}  next-type={other:.4f}  lum={an[1]:.2f}"
                           f"{'  UNSURE' if unsure else ''}")
        return out

    # ---- persistence
    @staticmethod
    def _params():
        return np.array([C.SQ, C.BLUR_SIGMA, C.EDGE_IGNORE, C.FG_THR], np.float32)

    def save(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(path, T=self.T, kinds=self.kinds, whites=self.whites, thr=self.lum_thr,
                            learned=self.learned, lums=self.lums, kind_thr=self.kind_thr, kind_hg=self.kind_hg,
                            ver=TEMPLATE_VERSION, params=self._params())

    def load(self, path):
        """Load saved shapes; older files or changed analysis settings simply mean 'calibrate again'."""
        try:
            d = np.load(path)
            if int(d["ver"]) != TEMPLATE_VERSION or not np.array_equal(d["params"], self._params()):
                raise ValueError("outdated templates")
            self.T = d["T"].astype(np.float32)
            self.T2 = (self.T * self.T).sum(1)
            self.kinds, self.whites, self.lum_thr = d["kinds"], d["whites"].astype(bool), float(d["thr"])
            self.learned = d["learned"].astype(bool) if "learned" in d else np.zeros(len(self.kinds), bool)
            self.lums = d["lums"].astype(np.float32) if "lums" in d else None
            self.kind_thr = d["kind_thr"] if "kind_thr" in d else None
            self.kind_hg = d["kind_hg"] if "kind_hg" in d else None
            self.reset_cache()
        except Exception:
            self.T = self.T2 = self.kinds = self.whites = self.learned = self.lums = self.kind_thr = self.kind_hg = None
