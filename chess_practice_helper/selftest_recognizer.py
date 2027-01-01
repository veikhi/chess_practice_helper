"""Synthetic self-test for the shape-based piece recognizer (no Qt, no screen needed).

Draws a fake board with six distinct piece silhouettes (K and Q differ only by their tops, the hardest
pair), calibrates on the start position, then recognises random positions with sub-pixel jitter,
square highlights and legal-move hint dots.  Run:  python selftest_recognizer.py
"""
import time

import numpy as np
from scipy import ndimage

import board_parser as B
import config as C

SQ, HI = C.SQ, 8                      # output square size, supersampling factor
H = SQ * HI
yy, xx = np.mgrid[0:H, 0:H] / H


def rect(x0, y0, x1, y1): return (xx >= x0) & (xx <= x1) & (yy >= y0) & (yy <= y1)
def ell(cx, cy, rx, ry): return ((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2 <= 1


def shape(kind):
    m = rect(.27, .78, .73, .86)
    if kind == "P": m |= ell(.5, .36, .11, .11) | ell(.5, .62, .15, .18)
    if kind == "R": m |= rect(.34, .35, .66, .78) | rect(.28, .22, .72, .35)
    if kind == "N": m |= ell(.44, .4, .2, .14) | rect(.42, .4, .68, .78) | rect(.25, .3, .36, .45)
    if kind == "B": m |= ell(.5, .52, .14, .27) | ell(.5, .2, .06, .06)
    if kind == "Q": m |= rect(.35, .4, .65, .78) | rect(.28, .28, .72, .4) | \
        np.logical_or.reduce([ell(x, .22, .045, .045) for x in (.3, .4, .5, .6, .7)])
    if kind == "K": m |= rect(.35, .4, .65, .78) | rect(.28, .28, .72, .4) | rect(.47, .08, .53, .3) | rect(.41, .15, .59, .21)
    return m


OUT = {k: ndimage.binary_dilation(shape(k), iterations=HI) for k in "PNBRQK"}
IN = {k: shape(k) for k in "PNBRQK"}
LIGHT, DARK = np.array([240, 217, 181.]), np.array([181, 136, 99.])
rng = np.random.default_rng(1)


def square(bg, sym=None, jitter=(0, 0), tint=None, dot=False):
    img = np.empty((H, H, 3)); img[:] = bg
    if tint is not None:
        img = img * .6 + np.array(tint) * .4
    if dot:
        img[ell(.5, .5, .16, .16)] = img[ell(.5, .5, .16, .16)] * .75 + 20
    if sym:
        dx, dy = int(round(jitter[0] * HI)), int(round(jitter[1] * HI))
        o, i = np.roll(OUT[sym.upper()], (dy, dx), (0, 1)), np.roll(IN[sym.upper()], (dy, dx), (0, 1))
        img[o] = (15, 15, 15) if sym.isupper() else (5, 5, 5)
        img[i] = (250, 250, 250) if sym.isupper() else (45, 45, 48)
    return img.reshape(SQ, HI, SQ, HI, 3).mean(axis=(1, 3))


def board(pos, jit=0.8, highlight=(), dots=()):
    img = np.zeros((8 * SQ, 8 * SQ, 3))
    for r in range(8):
        for c in range(8):
            bg = LIGHT if (r + c) % 2 == 0 else DARK
            j = tuple(rng.uniform(-jit, jit, 2))
            img[r * SQ:(r + 1) * SQ, c * SQ:(c + 1) * SQ] = square(
                bg, pos.get((r, c)), j, (255, 255, 0) if (r, c) in highlight else None, (r, c) in dots)
    return np.clip(img, 0, 255).astype(np.uint8)


def start(white_bottom=True):
    back, pos = "RNBQKBNR", {}
    for c in range(8):
        pos[(7, c)], pos[(6, c)], pos[(1, c)], pos[(0, c)] = back[c], "P", "p", back[c].lower()
    if not white_bottom:
        pos = {(7 - r, 7 - c): s for (r, c), s in pos.items()}
    return pos


def main():
    rec = B.PieceRecognizer()
    for wb in (True, False):
        ok, msg, got = rec.calibrate(board(start(wb)))
        print(f"calibrate (white_bottom={wb}): ok={ok} detected_wb={got} – {msg}")
        assert ok and got == wb
    stats = dict(total=0, right=0, wrong=0, unsure=0, dot_bad=0, dots=0)
    t_full, t_inc = [], []
    for trial in range(40):
        n = rng.integers(6, 30)
        sq = rng.permutation(64)[:n]
        pos = {(s // 8, s % 8): rng.choice(list("PNBRQKpnbrqk")) for s in sq}
        empty = [(r, c) for r in range(8) for c in range(8) if (r, c) not in pos]
        dots = {empty[i] for i in rng.permutation(len(empty))[:rng.integers(0, 20)]}
        hl = {(r, c) for r in range(8) for c in range(8) if rng.random() < .1}
        img = board(pos, jit=1.2, highlight=hl, dots=dots)
        rec.reset_cache()
        t0 = time.perf_counter(); grid = rec.recognize(img); t_full.append(time.perf_counter() - t0)
        for r in range(8):
            for c in range(8):
                exp, got = pos.get((r, c)), grid[r][c]
                if (r, c) in dots:
                    stats["dots"] += 1; stats["dot_bad"] += (got is not None) or ((r, c) in rec.last_unsure)
                    continue
                stats["total"] += 1
                if got == exp: stats["right"] += 1
                elif (r, c) in rec.last_unsure: stats["unsure"] += 1
                else: stats["wrong"] += 1; print("  WRONG", (r, c), exp, "->", got)
        img2 = img.copy(); img2[:SQ, :SQ] = img[SQ:2 * SQ, SQ:2 * SQ]      # change one square
        t0 = time.perf_counter(); rec.recognize(img2); t_inc.append(time.perf_counter() - t0)
    t0 = time.perf_counter(); rec.recognize(img2); t_same = time.perf_counter() - t0
    print(stats)
    print(f"full frame {np.mean(t_full) * 1e3:.1f} ms | one changed square {np.mean(t_inc) * 1e3:.1f} ms | identical frame {t_same * 1e3:.2f} ms")
    print("accuracy %.2f%%  wrong labels: %d  unsure: %d  hint dots misread: %d/%d" % (
        100 * stats["right"] / stats["total"], stats["wrong"], stats["unsure"], stats["dot_bad"], stats["dots"]))
    return stats


if __name__ == "__main__":
    main()
