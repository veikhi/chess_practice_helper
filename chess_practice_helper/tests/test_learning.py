"""Self-improving recognition: learning what a glowing / ringed piece looks like, safely."""
import numpy as np
import pytest

import board_parser as B
import config as C
import selftest_recognizer as S

SQ = C.SQ


def glow(img, r, c, strength=0.95, colour=(225, 40, 40)):
    """A radial red 'check glow' over one square, like the one sites paint behind a king in check."""
    out = img.copy()
    yy, xx = np.mgrid[0:SQ, 0:SQ]
    a = np.clip(1 - np.hypot(yy - 23.5, xx - 23.5) / 24, 0, 1)[..., None] * strength
    t = out[r * SQ:(r + 1) * SQ, c * SQ:(c + 1) * SQ].astype(float)
    out[r * SQ:(r + 1) * SQ, c * SQ:(c + 1) * SQ] = (t * (1 - a) + np.array(colour) * a).astype(np.uint8)
    return out


@pytest.fixture
def rec():
    S.rng = np.random.default_rng(7)                      # the renderer's jitter is shared state: make each test repeatable
    r = B.PieceRecognizer()
    ok, msg, _ = r.calibrate(S.board(S.start(True), jit=0.6))
    assert ok, msg
    return r


def truth_of(pos):
    return dict(pos)


def test_a_glowing_king_is_unreadable_until_it_is_learned(rec):
    pos = S.start(True)
    img = glow(S.board(pos, jit=0.6), 7, 4)
    grid = rec.recognize(img)
    assert grid[7][4] is None and (7, 4) in rec.last_unsure, "the synthetic glow should defeat the scanner"
    added = rec.learn(img, truth_of(pos))
    assert added >= 1 and rec.learned.sum() == added
    assert rec.recognize(glow(S.board(pos, jit=1.0), 7, 4))[7][4] == "K"            # a fresh picture, new jitter
    assert (7, 4) not in rec.last_unsure


def test_learning_never_breaks_normal_recognition(rec):
    pos = S.start(True)
    rec.learn(glow(S.board(pos, jit=0.6), 7, 4), truth_of(pos))
    rng = np.random.default_rng(5)
    wrong = total = 0
    for _ in range(25):
        n = int(rng.integers(8, 30))
        p = {(int(s) // 8, int(s) % 8): str(rng.choice(list("PNBRQKpnbrqk"))) for s in rng.permutation(64)[:n]}
        grid = rec.recognize(S.board(p, jit=1.2))
        for r in range(8):
            for c in range(8):
                if (r, c) in p:
                    total += 1
                    wrong += grid[r][c] not in (p[(r, c)], None)
    assert wrong == 0 and total > 200


def test_learned_looks_are_capped_per_piece(rec):
    pos = S.start(True)
    for i in range(12):                                   # many slightly different glows of the same king
        img = glow(S.board(pos, jit=1.5), 7, 4, strength=0.93 + 0.004 * i, colour=(225, 40 + 6 * i, 40))
        rec.learn(img, {(7, 4): "K"})
    mask = (rec.kinds == "K") & rec.whites & rec.learned
    assert 0 < mask.sum() <= C.LEARN_CAP


def test_a_look_that_is_already_known_is_not_learned_again(rec):
    pos = S.start(True)
    img = glow(S.board(pos, jit=0.6), 7, 4)
    rec.learn(img, truth_of(pos))
    n = len(rec.kinds)
    assert rec.learn(img, truth_of(pos)) == 0 and len(rec.kinds) == n


def test_learned_looks_survive_save_and_load_and_can_be_forgotten(rec, tmp_path):
    pos = S.start(True)
    img = glow(S.board(pos, jit=0.6), 7, 4)
    rec.learn(img, truth_of(pos))
    rec.save(tmp_path / "t.npz")
    r2 = B.PieceRecognizer()
    r2.load(tmp_path / "t.npz")
    assert r2.ready and r2.learned.sum() == rec.learned.sum() > 0
    assert r2.recognize(glow(S.board(pos, jit=0.9), 7, 4))[7][4] == "K"
    r2.forget_learned()
    assert not r2.learned.any() and r2.recognize(glow(S.board(pos, jit=0.9), 7, 4))[7][4] is None


def test_recalibrating_starts_from_scratch(rec):
    pos = S.start(True)
    rec.learn(glow(S.board(pos, jit=0.6), 7, 4), truth_of(pos))
    assert rec.learned.any()
    rec.calibrate(S.board(pos, jit=0.6))
    assert not rec.learned.any()


@pytest.mark.parametrize("seed", range(40))
def test_a_glow_never_flips_a_piece_to_the_wrong_side(seed):
    """A dark glow over a white king used to make it read as a *black* king (a confident wrong label). Now it is either
    read right or reported unreadable - and learning then fixes it."""
    S.rng = np.random.default_rng(seed)
    rec = B.PieceRecognizer()
    assert rec.calibrate(S.board(S.start(True), jit=0.6))[0]
    pos = S.start(True)
    img = glow(S.board(pos, jit=0.6), 7, 4)
    assert rec.recognize(img)[7][4] in ("K", None)
    assert rec.learn(img, dict(pos)) >= 0
    assert rec.recognize(glow(S.board(pos, jit=0.9), 7, 4))[7][4] in ("K", None)


def test_a_learned_white_king_glow_is_not_mistaken_for_a_glowing_black_king(rec):
    """A check glow merges into a plain disc, so a look learned from the white king's glow must not make a black king
    under the same glow read as a white one."""
    pos = S.start(True)
    rec.learn(glow(S.board(pos, jit=0.6), 7, 4), truth_of(pos))
    assert rec.learned.any()
    for jit in (0.6, 1.0, 1.4):
        got = rec.recognize(glow(S.board(pos, jit=jit), 0, 4))[0][4]               # the BLACK king (e8) in the same glow
        assert got in ("k", None), got
        rec.reset_cache()
        assert rec.recognize(glow(S.board(pos, jit=jit), 7, 4))[7][4] == "K"        # the white king's glow is read right


def test_learned_brightness_is_saved_and_survives_forgetting(rec, tmp_path):
    pos = S.start(True)
    rec.learn(glow(S.board(pos, jit=0.6), 7, 4), truth_of(pos))
    n = len(rec.kinds)
    assert len(rec.lums) == n == len(rec.learned)
    rec.save(tmp_path / "t.npz")
    r2 = B.PieceRecognizer()
    r2.load(tmp_path / "t.npz")
    assert len(r2.lums) == n and np.allclose(r2.lums, rec.lums)
    r2.forget_learned()
    assert len(r2.lums) == len(r2.kinds) == 32
