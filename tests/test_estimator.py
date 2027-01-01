import io
import json

import pytest

from think_time_estimator import (EstimateRequest, TableError, ThinkTimeTable,
                                  estimate_think_time, win_prob)
from think_time_estimator.cli import serve
from think_time_estimator.estimator import classify, rating_band, tc_bucket
from think_time_estimator.table import make_key

# Quiet middlegame, no captures or hanging pieces.
QUIET = "r2q1rk1/ppp2ppp/2np1n2/4p3/4P3/2NP1N2/PPP2PPP/R2Q1RK1 w - - 0 15"
ENDGAME = "8/5pk1/6p1/8/8/6P1/5PK1/8 w - - 0 40"
FLAT = [{"move": m, "cp": c} for m, c in
        (("a2a3", 20), ("h2h3", 18), ("d1d2", 15), ("f1e1", 12))]
SPREAD_POLICY = {"a2a3": 0.2, "h2h3": 0.2, "d1d2": 0.2, "f1e1": 0.2}


def bucket(**kw):
    return classify(EstimateRequest(**kw)).bucket


def row(n, p=0.02):
    return {"n": n, "p25": p / 2, "p50": p, "p75": p * 2, "p90": p * 3,
            "p50_sec": 3.0, "p50_net_sec": 1.0}


def test_win_prob_gap_shrinks_away_from_equality():
    gaps = [win_prob(base + 150) - win_prob(base) for base in (20, 200, 500, 800)]
    assert gaps == sorted(gaps, reverse=True) and gaps[0] > 4 * gaps[-1]
    assert win_prob(0) == 0.5
    assert win_prob(mate=2) == 1.0 and win_prob(mate=-2) == 0.0


def test_book():
    assert bucket(moves=["e2e4", "e7e5", "g1f3"]) == "book"


def test_easy_variants():
    assert bucket(legal_moves=["a1a2", "a1b1"]) == "easy"
    assert bucket(fen=QUIET, policy={"a2a3": 0.7}) == "easy"
    assert bucket(moves=["e2e4", "d7d5", "e4d5"], ply=21) == "easy"  # one recapture


def test_critical_variants():
    lines = [{"move": "a2a3", "cp": 200}, {"move": "h2h3", "cp": -100}]
    assert bucket(fen=QUIET, candidates=lines) == "critical"
    assert bucket(fen=QUIET, eval_cp=250, prev_eval_cp=0) == "critical"
    assert bucket(fen=QUIET, candidates=lines, policy={"h2h3": 0.8}) == "critical"  # trap


def test_branching_endgame_unclassified():
    assert bucket(fen=QUIET, candidates=FLAT, policy=SPREAD_POLICY) == "branching"
    assert bucket(fen=QUIET, candidates=FLAT) == "branching"
    assert bucket(fen=ENDGAME) == "endgame"
    assert bucket(fen=QUIET) == "unclassified"
    assert bucket(legal_moves=["a2a3", "a2a4", "b2b3"]) == "unclassified"


@pytest.mark.parametrize("kw", [{}, {"fen": "nonsense"}, {"fen": QUIET, "policy": {"a2a3": 2}},
                                {"fen": QUIET, "rating": float("nan")}])
def test_invalid_requests(kw):
    with pytest.raises(ValueError):
        estimate_think_time(EstimateRequest(**kw), ThinkTimeTable.builtin_prior())


def test_fallback_hierarchy():
    steps = [("exact", ("blitz", "1400-1600", "middlegame", "easy")),
             ("tc+band+bucket", ("blitz", "1400-1600", "any", "easy")),
             ("tc+phase+bucket", ("blitz", "any", "middlegame", "easy")),
             ("tc+bucket", ("blitz", "any", "any", "easy")),
             ("tc+band+phase", ("blitz", "1400-1600", "middlegame", "any")),
             ("tc+band", ("blitz", "1400-1600", "any", "any")),
             ("tc", ("blitz", "any", "any", "any"))]
    rows = {make_key(*parts): row(500) for _, parts in steps}
    for level, parts in steps:
        table = ThinkTimeTable(rows, 200)
        assert table.lookup("blitz", "1400-1600", "middlegame", "easy")[1] == level
        rows[make_key(*parts)] = row(10)  # now below min_samples
    assert ThinkTimeTable(rows).lookup("blitz", "1400-1600", "middlegame", "easy")[1] \
        == "builtin_prior"


def test_seconds_and_clock_pressure():
    table = ThinkTimeTable.builtin_prior()
    req = EstimateRequest(fen=QUIET, time_control="180+2", rating=1500, remaining_clock_sec=100)
    out = estimate_think_time(req, table)
    assert out.sec_range == pytest.approx((out.pct_range[0] * 100, out.pct_range[1] * 100))
    req.remaining_clock_sec = 8
    out = estimate_think_time(req, table)
    assert "clock_pressure" in out.context_tags and out.sec_range[1] <= 4
    req.remaining_clock_sec = None
    assert estimate_think_time(req, table).sec_range is None


@pytest.mark.parametrize("suffix", [".json", ".npz"])
def test_artifact_roundtrip(tmp_path, suffix):
    table = ThinkTimeTable({"blitz|any|any|any": row(300)}, 200, {"source": "test"})
    loaded = ThinkTimeTable.load(table.save(tmp_path / f"t{suffix}"))
    assert loaded.rows == table.rows and loaded.checksum == table.checksum


def test_artifact_tamper_and_version(tmp_path):
    path = ThinkTimeTable({"blitz|any|any|any": row(300)}).save(tmp_path / "t.json")
    data = json.loads(path.read_text())
    data["rows"]["blitz|any|any|any"]["n"] = 301
    path.write_text(json.dumps(data))
    with pytest.raises(TableError, match="checksum"):
        ThinkTimeTable.load(path)
    data["schema_version"] = 99
    path.write_text(json.dumps(data))
    with pytest.raises(TableError, match="schema_version"):
        ThinkTimeTable.load(path)


def test_ipc_survives_bad_input():
    stdin = io.StringIO('nope\n[1]\n{"id":1,"fen":"%s"}\n{"id":2,"x":1}\n{"cmd":"shutdown"}\n'
                        % QUIET)
    stdout = io.StringIO()
    serve(ThinkTimeTable.builtin_prior(), stdin=stdin, stdout=stdout)
    out = [json.loads(x) for x in stdout.getvalue().splitlines()]
    assert out[0]["event"] == "ready"
    assert [o["ok"] for o in out[1:]] == [False, False, True, False]


def test_bands_and_time_controls():
    assert [rating_band(r) for r in (900, 1199, 1200, 1800, 2500)] == \
        ["1000-1200", "1000-1200", "1200-1400", "1800+", "1800+"]
    assert [tc_bucket(*t) for t in ((60, 0), (180, 2), (600, 0), (1800, 0))] == \
        ["bullet", "blitz", "rapid", "classical"]
