import io
import json
import subprocess
import sys
import urllib.error
import urllib.parse
from pathlib import Path

import pytest

from think_time_estimator.collect import (Client, CollectError, Collector, Config,
                                          parse_timestamp)
from think_time_estimator.mine import iter_raw_games, open_pgn


def pgn(gid, clocks=True, rating=1500, tc="180+2", event="Rated Blitz game"):
    c = " { [%clk 0:03:00] }" if clocks else ""
    return (f'[Event "{event}"]\n[Site "https://lichess.org/{gid}"]\n[Result "1-0"]\n'
            f'[UTCDate "2026.03.01"]\n[UTCTime "12:00:00"]\n[WhiteElo "{rating}"]\n'
            f'[BlackElo "{rating}"]\n[TimeControl "{tc}"]\n\n1. e4{c} e5{c} 1-0\n\n')


def game(n, **kw):
    gid = f"game{n:04d}"
    return {"id": gid, "createdAt": 1_700_000_000_000 + n, "rated": True, "pgn": pgn(gid, **kw)}


class Body(io.BytesIO):
    """NDJSON response; optionally drops the connection after the given lines."""
    def __init__(self, items, drop=False):
        super().__init__(b"\n" + b"".join(json.dumps(i).encode() + b"\n" for i in items))
        self.drop = drop

    def __iter__(self):
        while line := self.readline():
            yield line
        if self.drop:
            raise ConnectionResetError("dropped")


class Api:
    """Pops scripted replies, or serves a user's history honouring max and until."""
    def __init__(self, history=(), script=()):
        self.history, self.script, self.requests = list(history), list(script), []

    def __call__(self, request, timeout):
        self.requests.append(request)
        if self.script:
            reply = self.script.pop(0)
            if isinstance(reply, int):
                raise urllib.error.HTTPError(request.full_url, reply, "x", {}, None)
            return reply
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(request.full_url).query))
        until = int(q.get("until", 2**62))
        found = sorted((g for g in self.history if g["createdAt"] <= until),
                       key=lambda g: -g["createdAt"])
        return Body(found[:int(q["max"])])


def collect(tmp_path, api, name="g.pgn", **kw):
    sleeps = []
    cfg = Config(out=tmp_path / name, **kw)
    client = Client(cfg, opener=api, sleep=sleeps.append, clock=lambda: 0.0, token="secret")
    return Collector(cfg, client).run(), sleeps, cfg.out


def ids_in(path):
    with open_pgn(str(path)) as fh:
        return [h["Site"][-8:] for h, _ in iter_raw_games(fh)]


def test_pagination_headers_and_politeness(tmp_path):
    api = Api([game(n) for n in range(7)])
    out, sleeps, path = collect(tmp_path, api, users=["Someone"], page_size=3, delay=2)
    assert out["written"] == 7 and len(ids_in(path)) == 7
    assert len(api.requests) == 4                      # 3 + 3 + 1 games, then empty page
    assert sleeps == [2, 2, 2]
    first = api.requests[0]
    assert first.get_header("User-agent").startswith("chess-think-time-estimator/")
    assert first.get_header("Authorization") == "Bearer secret"
    assert "clocks=true" in first.full_url and "evals=true" in first.full_url


def test_filters_and_dedup(tmp_path):
    games = [game(1), game(2, clocks=False), game(3, rating=2500), game(4, tc="600+0")]
    api = Api(games)
    out, _, path = collect(tmp_path, api, users=["aa", "bb"], time_controls=("blitz",),
                           max_rating=2000)
    assert ids_in(path) == ["game0001"]
    assert out["written"] == 1 and out["deduplicated"] == 4 and out["clock_valid"] == 3
    assert out["skipped"] == {"no_clock": 1, "rating_range": 1, "time_control": 1}


@pytest.mark.parametrize("status, waits", [(429, [60, 120]), (503, [2, 4])])
def test_backoff(tmp_path, status, waits):
    api = Api([game(1)], script=[status, status])
    out, sleeps, _ = collect(tmp_path, api, users=["aa"], delay=0)
    assert sleeps == waits and out["written"] == 1


def test_retries_exhausted_and_missing_user(tmp_path):
    out, _, _ = collect(tmp_path, Api(script=[429] * 3), users=["aa"], max_retries=2, delay=0)
    assert out["status"] == "incomplete" and "giving up" in out["failed_sources"]["run"]
    out, _, _ = collect(tmp_path, Api(script=[404]), "h.pgn", users=["nobody"])
    assert out["status"] == "incomplete" and "nobody" in out["failed_sources"]


def test_dropped_stream_continues_from_cursor(tmp_path):
    games = [game(n) for n in range(4)]
    api = Api(games, script=[Body([games[3], games[2]], drop=True)])
    out, _, path = collect(tmp_path, api, users=["aa"], delay=0)
    assert sorted(ids_in(path)) == [g["id"] for g in games] and out["deduplicated"] == 0
    assert f"until={games[2]['createdAt'] - 1}" in api.requests[1].full_url


@pytest.mark.parametrize("name", ["g.pgn", "g.pgn.zst"])
def test_resume(tmp_path, name):
    if name.endswith("zst"):
        pytest.importorskip("zstandard")
    games = [game(n) for n in range(6)]
    _, _, path = collect(tmp_path, Api(games), name, users=["aa"], per_user=2)
    with open(path, "ab") as fh:
        fh.write(b"half-written junk from a crash")
    with pytest.raises(CollectError, match="--resume"):
        collect(tmp_path, Api(games), name, users=["aa"])
    with pytest.raises(CollectError, match="filters differ"):
        collect(tmp_path, Api(games), name, users=["aa"], resume=True, rated_only=True)
    api = Api(games)
    out, _, _ = collect(tmp_path, api, name, users=["aa"], resume=True)
    assert out["written"] == 6 and out["deduplicated"] == 0
    assert sorted(ids_in(path)) == [g["id"] for g in games]
    assert f"until={games[4]['createdAt'] - 1}" in api.requests[0].full_url
    api = Api(games)
    collect(tmp_path, api, name, users=["aa"], resume=True)
    assert api.requests == []                          # exhausted user is not refetched


def test_ids_batched_and_resumed(tmp_path):
    ids = [f"game{n:04d}" for n in range(301)]
    api = Api(script=[Body([game(0)]), Body([game(300)])])
    out, _, _ = collect(tmp_path, api, ids=ids, delay=0)
    assert [len(r.data.split(b",")) for r in api.requests] == [300, 1]
    assert api.requests[0].get_method() == "POST"
    assert out["written"] == 2 and out["skipped"]["id_not_returned"] == 299
    api = Api()
    collect(tmp_path, api, ids=ids, resume=True)
    assert api.requests == []


def test_local_directory_and_quota(tmp_path):
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "a.pgn").write_text(pgn("aaaaaaaa") + pgn("bbbbbbbb") + pgn("aaaaaaaa"))
    out, _, path = collect(tmp_path, Api(), inputs=[folder], max_games=1)
    assert out["status"] == "quota_reached" and ids_in(path) == ["aaaaaaaa"]
    out, _, path = collect(tmp_path, Api(), inputs=[folder], resume=True)
    assert ids_in(path) == ["aaaaaaaa", "bbbbbbbb"] and out["deduplicated"] == 1


def test_timestamps():
    assert parse_timestamp("1970-01-02") == 86_400_000
    assert parse_timestamp("1970-01-01", end_of_day=True) == 86_399_999


def test_predict_does_not_import_collector():
    code = ("import sys\nfrom think_time_estimator.cli import main\n"
            "main(['predict','--json','{\"moves\":[\"e2e4\"]}'])\n"
            "bad={'think_time_estimator.collect','urllib.request','sqlite3'}&set(sys.modules)\n"
            "assert not bad, bad\n")
    src = str(Path(__file__).parents[1] / "src")
    subprocess.run([sys.executable, "-c", code], check=True, capture_output=True,
                   env={**__import__("os").environ, "PYTHONPATH": src})
