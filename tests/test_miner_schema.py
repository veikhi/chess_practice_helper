import json

import pytest

from think_time_estimator import ThinkTimeTable
from think_time_estimator.cli import main
from think_time_estimator.mine import extract_records, iter_raw_games, open_pgn, reject_reason

zstandard = pytest.importorskip("zstandard")

PGN = '''[Event "Rated Blitz game"]
[Site "https://example.invalid/{gid}"]
[Result "1-0"]
[WhiteElo "1500"]
[BlackElo "1650"]
[TimeControl "180+2"]
[Termination "Normal"]

1. e4 {{ [%clk 0:03:00] }} 1... e5 {{ [%clk 0:03:00] }} 2. Nf3 {{ [%clk 0:02:52] }} 2... Nc6 {{ [%clk 0:03:01] }} 3. Bb5 {{ [%clk 0:02:54] }} 3... a6 {{ [%clk 0:02:40] }} 1-0

'''
FIELDS = {"time_spent_sec", "remaining_clock_sec", "base_sec", "increment_sec",
          "time_control_bucket", "rating_band", "ply", "phase", "fen", "played_move",
          "fraction_of_remaining_clock", "increment_adjusted_sec", "clock_pressure", "bucket"}


def archive(tmp_path, games=3):
    """Each game is its own zstd frame, like a multi-frame dump."""
    path = tmp_path / "sample.pgn.zst"
    cctx = zstandard.ZstdCompressor()
    path.write_bytes(b"".join(cctx.compress(PGN.format(gid=i).encode()) for i in range(games)))
    return path


def test_multiframe_stream_and_clock_math(tmp_path):
    with open_pgn(str(archive(tmp_path))) as stream:
        games = list(iter_raw_games(stream))
    assert len(games) == 3
    headers, moves = games[0]
    assert reject_reason(headers, moves) is None
    records = extract_records(headers, moves)
    assert FIELDS <= records[0].keys()
    assert [r["ply"] for r in records] == [3, 4, 5, 6]      # first moves skipped
    assert records[0]["time_spent_sec"] == 10               # 180 - 172 + 2
    assert records[0]["fraction_of_remaining_clock"] == pytest.approx(10 / 180)
    assert records[0]["increment_adjusted_sec"] == 8
    assert records[1]["rating_band"] == "1600-1800"


def test_filters():
    headers = {"Result": "*", "TimeControl": "180+2"}
    assert reject_reason(headers, "%clk") == "unfinished"
    headers.update(Result="1-0", Termination="Abandoned")
    assert reject_reason(headers, "%clk") == "abandoned_or_infraction"
    good = {"TimeControl": "180+2", "WhiteElo": "1500", "BlackElo": "1500"}
    assert extract_records(good, "1. e4 e5 2. Ke3 *") is None


def test_end_to_end(tmp_path, capsys):
    out = tmp_path / "think_time_table.json"
    assert main(["mine", str(archive(tmp_path, 60)), "-o", str(out),
                 "--min-samples", "10", "--records", str(tmp_path / "r.jsonl.gz")]) == 0
    table = ThinkTimeTable.load(out)
    assert table.rows["blitz|any|any|any"]["n"] == 240
    assert (tmp_path / "think_time_table.validation.md").is_file()
    assert main(["validate", str(tmp_path / "think_time_table.stats.npz")]) == 0
    capsys.readouterr()
    assert main(["predict", "--table", str(out), "--json", '{"moves":["e2e4"]}']) == 0
    assert json.loads(capsys.readouterr().out)["ok"]


def test_workers_give_identical_output(tmp_path):
    source = str(archive(tmp_path, 60))
    results = []
    for workers in (1, 3):
        out = tmp_path / f"w{workers}.json"
        records = tmp_path / f"w{workers}.jsonl"
        assert main(["mine", source, "-o", str(out), "--records", str(records),
                     "--min-samples", "10", "--max-games", "37", "--sample-every", "1",
                     "--workers", str(workers)]) == 0
        table = ThinkTimeTable.load(out)
        results.append((table.rows, table.meta["stats"], records.read_text()))
    assert results[0] == results[1] and results[0][1]["accepted"] == 37
