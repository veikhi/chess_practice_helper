# Chess Think-Time Estimator

Suggests how long to think on a position, as a fraction of remaining clock and in seconds.

**Fair play:** for practice, bot games and post-game review only. Do not use it during
rated or competitive games against people. Time advice based on engine lines is
outside assistance.

**No mined data is included.** Until you run `tt-mine`, ranges come from a hand-set
prior (`fallback_used: "builtin_prior"`, low confidence). Those numbers are guesses.

## Quick start

```bash
pip install -e ".[dev]"
pytest
tt-predict --json-file request.json     # or --json '{"moves":["e2e4"]}'
tt-predict --stdin                      # persistent JSON-Lines mode
```

Use `--json-file` or stdin on Windows; PowerShell quoting of inline JSON is unreliable.

## Mining

Download a standard-rated monthly `.pgn.zst` from database.lichess.org, then:

```bash
tt-mine lichess_db_standard_rated_YYYY-MM.pgn.zst -o think_time_table.json \
    --max-games 200000 --sample-every 20
```

Outputs the table, `*.stats.npz`, and `*.validation.json/.md`. `tt-validate X.stats.npz`
reruns the report (exit code 3 means some pair is not distinct).

**Important: Lichess dumps have no candidate lines or human policy.** A plain run uses
legal moves, recaptures, tactics, material and, where present, `%eval` swings.
It produces **no `branching` samples**, so that comparison reports `insufficient_data`.
For a full table, add signals:

```bash
tt-mine dump.pgn.zst --max-games 5000 --engine stockfish.exe --engine-nodes 20000 \
    --policy-plugin my_policy:predict
```

This is far slower. Add `--workers N` (up to your core count) to spread parsing and
engine work over processes; each worker starts its own engine. Without an engine the table
is the same for any worker count. With one, results can differ slightly because each
engine keeps its own hash. Collection stays one request at a time. Use the same kinds of signal at mining and runtime: a table mined
with engine lines describes different buckets from one mined without.
`--sample-every` spreads the sample across the month rather than its first days.

## Collecting data

`tt-collect` builds a PGN for `tt-mine` without a monthly download.

```bash
tt-collect -o data/games.pgn.zst --users-file users.txt --per-user 200 \
    --tc blitz,rapid --rated-only --min-rating 1000 --max-games 20000 --since 2026-01-01
tt-collect -o data/games.pgn.zst ...same arguments... --resume
tt-collect -o data/byid --id q7ZvsdUF --ids-file ids.txt
tt-collect -o data/local.pgn --input my_pgns/
tt-mine data/games.pgn.zst -o think_time_table.json
```

- Set `LICHESS_API_TOKEN` in the environment for authenticated limits. It is never written
  to disk. There is deliberately no command-line token option.
- Requests are sequential, `--delay` seconds apart. A `429` waits at least 60 s and doubles.
- Endpoints: `GET /api/games/user/{username}` and `POST /api/games/export/_ids`.
- Rating filters apply to **both** players. Standard chess with a clock on every move is
  always required. Bots, abandoned games and ultrabullet are dropped, as in the miner.
- `--resume` needs the same filters; quotas and sources may change. A user whose history
  was exhausted is not checked again for newer games, so use a new `--out` for that.
- `evals` appear only on games Lichess has already analysed.
- Without `--users-file` diversity, a few heavy players dominate. Use many usernames of
  mixed ratings and a modest `--per-user`; check `n` per bin before trusting the table.
- `--max-scan` (default 5000) stops endless paging when filters reject most of a history.
- Exit codes: 0 done or quota reached, 1 bad arguments or state, 4 incomplete
  (see `failed_sources`; rerun with `--resume`), 130 interrupted.

The summary is printed and saved as `<out>.summary.json`: `status`, `fetched`, `written`,
`deduplicated`, `clock_valid` (unique games with complete clocks, before other filters),
`skipped` by reason, `failed_sources`.

The frozen `tt.exe` excludes the collector, so `predict` carries no network code from this
package. Run collection from a Python install.

## Classification

Evals become side-to-move win probability (`1/(1+exp(-0.00368208*cp))`) before any
comparison. The first matching rule wins:

| # | Rule | Bucket |
|---|---|---|
| 1 | at most 2 legal moves | easy |
| 2 | ply <= 14 and in opening set, or policy > 0.60 | book |
| 3 | most popular move loses >= 0.20 vs best | critical |
| 4 | exactly one recapture (and engine agrees, if given) | easy |
| 5 | best - second >= 0.20 | easy if findable (policy >= 0.40, or capture/check without policy), else critical |
| 6 | swing >= 0.15 or gap >= 0.10 | critical |
| 7 | policy > 0.60 | easy |
| 8 | high tension and candidates not flat | critical |
| 9 | endgame: only pawns/rooks, or each side <= 12 points of non-king material | endgame |
| 10 | top 3-4 within 0.05 and high policy entropy (either one if the other is absent) | branching |
| 11 | otherwise | unclassified |

`unclassified` is a deliberate sixth outcome. Forcing quiet positions into `branching`
would blur the distribution the validation is meant to test. It uses marginal rows.

Under 15 s remaining, the `clock_pressure` rows are used and kept out of normal bins.

## Using it from a host application

### A. Side-by-side helper (recommended)

Build with `scripts\build_exe.ps1 -Table think_time_table.json`, ship `dist\tt\` next to
the host, and keep one process running. Process start takes far longer than a query.

```python
import json, subprocess, sys

proc = subprocess.Popen(
    [tt_exe_path, "predict", "--stdin"],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    text=True, encoding="utf-8",
    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
ready = json.loads(proc.stdout.readline())
assert ready["protocol"] == 1

def estimate(request: dict) -> dict:          # serialise calls: one in flight
    proc.stdin.write(json.dumps(request) + "\n")
    proc.stdin.flush()
    return json.loads(proc.stdout.readline())
```

A real host should call this off its UI thread, add a timeout, and restart on EOF.

### B. Helper inside the host's bundle

```powershell
pyinstaller host.py --add-data "dist\tt;tt"
```
```python
tt_exe_path = os.path.join(getattr(sys, "_MEIPASS", "."), "tt", "tt.exe")
```

### C. In-process library

Install this package in the host's build environment and add the table:

```powershell
pyinstaller host.py --add-data "think_time_table.json;."
```
```python
import os, sys
from think_time_estimator import ThinkTimeTable, EstimateRequest, estimate_think_time

base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
table = ThinkTimeTable.load(os.path.join(base, "think_time_table.json"))  # once
result = estimate_think_time(EstimateRequest(fen=fen, remaining_clock_sec=95,
                                             time_control="180+2", rating=1500), table)
```

Table lookup order: `--table`, `TT_TABLE`, `_MEIPASS`, the exe's folder, package data, prior.

## Optional V2 model

```bash
pip install -e ".[v2,mine]"
tt-mine dump.pgn.zst --max-games 50000 --records records.jsonl.gz
python -m think_time_estimator.train_v2 records.jsonl.gz --out v2/
```

Trains p25/p50/p75 LightGBM models and compares pinball loss with a lookup baseline on
held-out games. It is a training script only; the runtime still uses the table.

## Limits

- Lichess `%clk` has 1 s resolution, so bullet fractions are coarse and p25 can be 0.
- Data describes what players **did**, not what would have been best.
- First move of each side, berserked players, bots, variants and abandoned games are skipped.
- Thresholds are reasonable starting points, not tuned values.
- Mining is pure Python. `--workers N` parses games in N processes, but a full monthly
  dump is still a very long run, so sample.
- Latency under 1 ms applies to the library or a running server, not process startup.

See `docs/SCHEMAS.md` for data contracts.
