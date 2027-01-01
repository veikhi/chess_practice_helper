"""Stream Lichess .pgn/.pgn.zst dumps into a distilled think-time table.

Memory is bounded: games are handled one at a time and only fixed-size histograms
are kept. Lichess dumps carry %clk (and %eval on a minority of games) but no
candidate lines or human policy, so pass --engine and/or --policy-plugin to get
`branching` samples and candidate-gap signals.
"""
from __future__ import annotations

import argparse
import gzip
import importlib
import io
import json
import re
import sys
from collections import Counter, deque
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from multiprocessing import util as mp_util
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path

import chess
import chess.engine
import chess.pgn
import numpy as np

from .estimator import (BOOK_LINES, BUCKETS, CLOCK_PRESSURE_SEC, MATE_CP, UNCLASSIFIED,
                        EstimateRequest, build_book, classify, parse_time_control,
                        rating_band, tc_bucket)
from .table import RATING_BANDS, TC_BUCKETS, ThinkTimeTable, make_key

# ---- histograms -------------------------------------------------------------
_F = np.geomspace(1e-4, 20.0, 320)
FRAC_EDGES = np.r_[-1e-4, _F]                 # first bin holds exact zeros
_S = np.geomspace(0.5, 20000.0, 260)
SEC_EDGES = np.r_[-_S[::-1], _S]              # symmetric: net time can be negative
QUANTILES = {"p25": 0.25, "p50": 0.50, "p75": 0.75, "p90": 0.90}


def _bin(edges: np.ndarray, value: float) -> int:
    return int(min(max(np.searchsorted(edges, value, side="right") - 1, 0), len(edges) - 2))


def hist_quantile(hist: np.ndarray, edges: np.ndarray, q: float) -> float:
    cum = np.cumsum(hist)
    target = q * cum[-1]
    i = int(np.searchsorted(cum, target, side="left"))
    lo, hi = edges[i], edges[i + 1]
    if lo <= 0 < hi:
        return 0.0
    before = cum[i - 1] if i else 0
    return float(lo + (hi - lo) * (target - before) / hist[i])


class Aggregator:
    def __init__(self):
        self.leaves: dict[tuple, list[np.ndarray]] = {}

    def add(self, rec: dict) -> None:
        bucket = "clock_pressure" if rec["clock_pressure"] else rec["bucket"]
        key = (rec["time_control_bucket"], rec["rating_band"], rec["phase"], bucket)
        h = self.leaves.get(key)
        if h is None:
            h = self.leaves[key] = [np.zeros(len(e) - 1, np.int64)
                                    for e in (FRAC_EDGES, SEC_EDGES, SEC_EDGES)]
        h[0][_bin(FRAC_EDGES, rec["fraction_of_remaining_clock"])] += 1
        h[1][_bin(SEC_EDGES, rec["time_spent_sec"])] += 1
        h[2][_bin(SEC_EDGES, rec["increment_adjusted_sec"])] += 1

    def marginals(self) -> dict[str, list[np.ndarray]]:
        out: dict[str, list[np.ndarray]] = {}
        for (tc, band, phase, bucket), hists in self.leaves.items():
            if bucket == "clock_pressure":
                keys = [(tc, b, "any", bucket) for b in (band, "any")]
            else:
                buckets = ["any"] if bucket == UNCLASSIFIED else [bucket, "any"]
                keys = [(tc, b, p, k) for b in (band, "any")
                        for p in (phase, "any") for k in buckets]
            for key in keys:
                name = make_key(*key)
                if name in out:
                    out[name] = [a + b for a, b in zip(out[name], hists)]
                else:
                    out[name] = [h.copy() for h in hists]
        return out

    def finalize(self, min_samples: int, meta: dict) -> tuple[ThinkTimeTable, dict]:
        rows, hists = {}, {}
        for key, (frac, sec, net) in self.marginals().items():
            row = {"n": int(frac.sum())}
            row.update({k: hist_quantile(frac, FRAC_EDGES, q) for k, q in QUANTILES.items()})
            row["p50_sec"] = hist_quantile(sec, SEC_EDGES, 0.5)
            row["p50_net_sec"] = hist_quantile(net, SEC_EDGES, 0.5)
            rows[key], hists[key] = row, frac
        return ThinkTimeTable(rows, min_samples, meta), hists


# ---- streaming input ----------------------------------------------------------
def open_pgn(path: str):
    if path.endswith(".zst"):
        import zstandard
        raw = open(path, "rb")
        # Large dumps are multi-frame and use long windows.
        reader = zstandard.ZstdDecompressor(max_window_size=2**31).stream_reader(
            raw, read_across_frames=True, closefd=True)
        return io.TextIOWrapper(reader, encoding="utf-8", errors="replace")
    return open(path, encoding="utf-8", errors="replace")


_HEADER = re.compile(r'^\[([A-Za-z0-9_]+)\s+"(.*)"\]\s*$')


def iter_raw_games(stream):
    """Yield (headers, movetext) without running the full PGN parser."""
    headers, moves = {}, []
    for line in stream:
        match = _HEADER.match(line)
        if match:
            if moves:
                yield headers, "".join(moves)
                headers, moves = {}, []
            headers[match[1]] = match[2]
        elif line.strip():
            moves.append(line)
    if moves:
        yield headers, "".join(moves)


def reject_reason(headers: dict, movetext: str) -> str | None:
    """Cheap header-only filtering, done before parsing."""
    if headers.get("Result") not in ("1-0", "0-1", "1/2-1/2"):
        return "unfinished"
    if headers.get("Termination", "Normal") not in ("Normal", "Time forfeit"):
        return "abandoned_or_infraction"
    if headers.get("Variant", "Standard") != "Standard" or "FEN" in headers:
        return "variant"
    if "BOT" in (headers.get("WhiteTitle"), headers.get("BlackTitle")):
        return "bot"
    try:
        base, inc = parse_time_control(headers["TimeControl"])
        ratings = int(headers["WhiteElo"]), int(headers["BlackElo"])
    except (KeyError, ValueError):
        return "missing_time_control_or_rating"
    if base <= 0 or base + 40 * inc < 29:
        return "ultrabullet"
    if max(ratings) < 1000:
        return "rating_below_1000"
    if "%clk" not in movetext:
        return "no_clock"
    return None


# ---- per-move extraction ------------------------------------------------------
def _white_pov(node):
    score = node.eval()
    return None if score is None else score.white()


def _stm_cp(score, turn: bool) -> float | None:
    if score is None:
        return None
    s = score if turn == chess.WHITE else -score
    return float(s.score(mate_score=MATE_CP))


class EngineProvider:
    def __init__(self, path: str, nodes: int = 20000, multipv: int = 4):
        self.engine = chess.engine.SimpleEngine.popen_uci(path)
        self.limit, self.multipv = chess.engine.Limit(nodes=nodes), multipv

    def __call__(self, board: chess.Board) -> list[dict]:
        out = []
        for info in self.engine.analyse(board, self.limit, multipv=self.multipv):
            if not info.get("pv"):
                continue
            score = info["score"].pov(board.turn)
            mate = score.mate()
            entry = {"move": info["pv"][0].uci()}
            entry.update({"cp": score.score()} if mate is None else {"mate": mate})
            out.append(entry)
        return out

    def close(self):
        self.engine.quit()


def extract_records(headers: dict, movetext: str, book=None, engine=None,
                    policy=None) -> list[dict] | None:
    """Return per-move records, or None if the game is corrupt."""
    game = chess.pgn.read_game(io.StringIO(movetext))
    if game is None or game.errors:
        return None
    base, inc = parse_time_control(headers["TimeControl"])
    tc = tc_bucket(base, inc)
    ratings = {chess.WHITE: int(headers["WhiteElo"]), chess.BLACK: int(headers["BlackElo"])}
    board = game.board()
    clocks: dict[bool, float] = {}
    skip: set[bool] = set()
    evals = [None]                       # white-POV eval of each position so far
    capture_square = None
    records = []
    for ply, node in enumerate(game.mainline(), start=1):
        turn, move = board.turn, node.move
        after = node.clock()
        if after is None:
            return None
        before = clocks.get(turn)
        clocks[turn] = after
        if before is None:               # first move: clock not running
            if after <= base / 2 + inc:  # berserked player: different time control
                skip.add(turn)
        elif turn not in skip and ratings[turn] >= 1000:
            spent = before - after + inc
            if spent >= -1.5:            # lower means time was added by the opponent
                spent = max(spent, 0.0)
                pressure = before < CLOCK_PRESSURE_SEC
                candidates = None
                if engine and not pressure:
                    candidates = engine(board)
                probs = None
                if policy and not pressure:
                    probs = policy(board.fen(), ratings[turn])
                info = classify(EstimateRequest(
                    fen=board.fen(), ply=ply, candidates=candidates, policy=probs,
                    eval_cp=_stm_cp(evals[-1], turn),
                    prev_eval_cp=_stm_cp(evals[-2], turn) if len(evals) > 1 else None,
                    last_capture_square=None if capture_square is None
                    else chess.square_name(capture_square)), book)
                records.append({
                    "game_id": headers.get("Site", ""), "ply": ply, "fen": board.fen(),
                    "played_move": move.uci(), "time_spent_sec": spent,
                    "increment_adjusted_sec": spent - inc,
                    "remaining_clock_sec": before, "base_sec": base, "increment_sec": inc,
                    "time_control_bucket": tc, "rating_band": rating_band(ratings[turn]),
                    "phase": info.phase, "bucket": info.bucket,
                    "clock_pressure": pressure,
                    "fraction_of_remaining_clock": spent / max(before, 1.0)})
        capture_square = move.to_square if board.is_capture(move) else None
        evals.append(_white_pov(node))
        board.push(move)
    return records


# ---- validation report --------------------------------------------------------
def validate(hists: dict[str, np.ndarray], min_samples: int = 200,
             ks_min: float = 0.10, ratio_min: float = 1.25) -> dict:
    """Practical distinctness of easy / branching / critical within tc and band."""
    comparisons = []
    for tc in TC_BUCKETS:
        for band in RATING_BANDS:
            found = {b: hists.get(make_key(tc, band, "any", b))
                     for b in ("easy", "branching", "critical")}
            if all(h is None for h in found.values()):
                continue
            for a, b in (("easy", "branching"), ("easy", "critical"), ("branching", "critical")):
                ha, hb = found[a], found[b]
                na, nb = (0 if h is None else int(h.sum()) for h in (ha, hb))
                item = {"time_control": tc, "rating_band": band, "a": a, "b": b,
                        "n_a": na, "n_b": nb}
                if min(na, nb) < max(min_samples, 1):
                    item["verdict"] = "insufficient_data"
                else:
                    ks = float(np.abs(np.cumsum(ha) / na - np.cumsum(hb) / nb).max())
                    ma, mb = (hist_quantile(h, FRAC_EDGES, 0.5) for h in (ha, hb))
                    ratio = max(ma, mb) / max(min(ma, mb), 1e-4)
                    item.update(ks=round(ks, 4), median_a=round(ma, 5), median_b=round(mb, 5),
                                median_ratio=round(ratio, 2),
                                verdict="distinct" if ks >= ks_min and ratio >= ratio_min
                                else "not_distinct")
                comparisons.append(item)
    counts = Counter(c["verdict"] for c in comparisons)
    overall = ("insufficient_data" if not counts["distinct"] + counts["not_distinct"]
               else "fail" if counts["not_distinct"]
               else "partial" if counts["insufficient_data"] else "pass")
    return {"overall": overall, "criteria": {"ks_min": ks_min, "median_ratio_min": ratio_min,
            "min_samples": min_samples}, "verdict_counts": dict(counts),
            "comparisons": comparisons}


def report_markdown(report: dict) -> str:
    lines = ["# Think-time validation", "", f"Overall: **{report['overall']}**", "",
             "Moves are clustered by game and player, so treat small differences with caution.",
             "", "| TC | Rating | Pair | n | KS | Median ratio | Verdict |",
             "|---|---|---|---|---|---|---|"]
    for c in report["comparisons"]:
        lines.append(f"| {c['time_control']} | {c['rating_band']} | {c['a']} / {c['b']} "
                     f"| {c['n_a']} / {c['n_b']} | {c.get('ks', '-')} "
                     f"| {c.get('median_ratio', '-')} | {c['verdict']} |")
    return "\n".join(lines) + "\n"


def write_report(report: dict, stem: Path) -> None:
    # Append suffixes: with_suffix() would turn "x.validation" into "x.json", the artifact.
    stem.with_name(stem.name + ".json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    stem.with_name(stem.name + ".md").write_text(report_markdown(report), encoding="utf-8")


def save_stats(path: Path, hists: dict[str, np.ndarray]) -> None:
    keys = sorted(hists)
    matrix = np.stack([hists[k] for k in keys])
    np.savez_compressed(path, keys=np.array(keys, dtype=np.str_), frac=matrix, edges=FRAC_EDGES)


def load_stats(path: str) -> dict[str, np.ndarray]:
    with np.load(path, allow_pickle=False) as z:
        if not np.array_equal(z["edges"], FRAC_EDGES):
            raise ValueError("stats file was written with different histogram edges")
        return dict(zip(map(str, z["keys"]), z["frac"]))


# ---- parallel extraction ------------------------------------------------------
CHUNK_GAMES = 16
_context: tuple = ()      # (book, engine, policy), one per process


def _init_context(book, engine_path, engine_nodes, policy_spec) -> None:
    global _context
    policy = None
    if policy_spec:
        module, _, func = policy_spec.partition(":")
        policy = getattr(importlib.import_module(module), func)
    engine = EngineProvider(engine_path, engine_nodes) if engine_path else None
    _context = (book, engine, policy)


def _close_context() -> None:
    if _context and _context[1]:
        _context[1].close()


def _init_worker(*args) -> None:
    _init_context(*args)
    mp_util.Finalize(None, _close_context, exitpriority=10)


def _extract_chunk(chunk: list) -> list:
    out = []
    for before, headers, movetext in chunk:
        try:
            records = extract_records(headers, movetext, *_context)
        except (ValueError, KeyError):
            records = None
        out.append((before, records))
    return out


def _eligible(inputs, sample_every: int, pending: Counter):
    """Yield games to parse. `pending` collects counts for games skipped on the way."""
    eligible = 0
    for path in inputs:
        with open_pgn(path) as stream:
            for headers, movetext in iter_raw_games(stream):
                pending["games_seen"] += 1
                reason = reject_reason(headers, movetext)
                if reason:
                    pending[reason] += 1
                    continue
                eligible += 1
                if (eligible - 1) % max(sample_every, 1):
                    continue
                yield Counter(pending), headers, movetext
                pending.clear()


def _results(games, workers: int, init_args: tuple):
    """Yield (skip_counts, records) in input order, with bounded read-ahead."""
    if workers == 1:
        _init_context(*init_args)
        try:
            for item in games:
                yield from _extract_chunk([item])
        finally:
            _close_context()
        return
    pool = ProcessPoolExecutor(workers, initializer=_init_worker, initargs=init_args)
    try:
        queue = deque()       # not pool.map: that would read the whole archive
        while True:
            while len(queue) < workers * 2:
                chunk = list(islice(games, CHUNK_GAMES))
                if not chunk:
                    break
                queue.append(pool.submit(_extract_chunk, chunk))
            if not queue:
                break
            yield from queue.popleft().result()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


# ---- orchestration ------------------------------------------------------------
def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("inputs", nargs="+", help=".pgn or .pgn.zst files")
    p.add_argument("-o", "--out", default="think_time_table.json", help=".json or .npz")
    p.add_argument("--min-samples", type=int, default=200)
    p.add_argument("--max-games", type=int, help="stop after this many ACCEPTED games")
    p.add_argument("--sample-every", type=int, default=1, help="use every Nth eligible game")
    p.add_argument("--records", help="also write per-move records (.jsonl or .jsonl.gz)")
    p.add_argument("--book", help="extra opening lines, one SAN line per row")
    p.add_argument("--engine", help="UCI engine path for candidate lines (slow)")
    p.add_argument("--engine-nodes", type=int, default=20000)
    p.add_argument("--policy-plugin", help="module:function(fen, rating) -> {uci: prob}")
    p.add_argument("--workers", type=int, default=1,
                   help="parser processes, each with its own engine (1-61)")


def run(args: argparse.Namespace) -> int:
    lines = list(BOOK_LINES)
    if args.book:
        lines += Path(args.book).read_text(encoding="utf-8").splitlines()
    book = build_book(lines)
    if not 1 <= args.workers <= 61:          # 61 is the Windows process-pool limit
        raise ValueError("--workers must be between 1 and 61")
    sink = None
    if args.records:
        opener = gzip.open if args.records.endswith(".gz") else open
        sink = opener(args.records, "wt", encoding="utf-8")

    agg, stats, pending = Aggregator(), Counter(), Counter()
    games = _eligible(args.inputs, args.sample_every, pending)
    results = _results(games, args.workers,
                       (book, args.engine, args.engine_nodes, args.policy_plugin))
    stopped = False
    try:
        for before, records in results:
            stats.update(before)
            if not records:
                stats["corrupt_or_empty"] += 1
                continue
            stats["accepted"] += 1
            for rec in records:
                agg.add(rec)
                stats["moves"] += 1
                stats[f"bucket_{rec['bucket']}"] += 1
                if sink:
                    sink.write(json.dumps(rec) + "\n")
            if stats["accepted"] % 5000 == 0:
                print(f"accepted {stats['accepted']} games", file=sys.stderr)
            if args.max_games and stats["accepted"] >= args.max_games:
                stopped = True
                break
        if not stopped:
            stats.update(pending)       # games skipped after the last parsed one
    except BrokenProcessPool as exc:
        raise OSError("a worker process died (check the engine and policy plugin)") from exc
    finally:
        results.close()
        games.close()
        if sink:
            sink.close()

    if not stats["moves"]:
        print(f"no usable moves found: {dict(stats)}", file=sys.stderr)
        return 1
    meta = {"source": "mined", "created_utc": datetime.now(timezone.utc).isoformat(),
            "inputs": [Path(p).name for p in args.inputs], "stats": dict(stats),
            "signals": {"engine": bool(args.engine), "policy": bool(args.policy_plugin)},
            "buckets": [*BUCKETS, UNCLASSIFIED]}
    table, hists = agg.finalize(args.min_samples, meta)
    out = table.save(args.out)
    save_stats(out.with_name(out.stem + ".stats.npz"), hists)
    report = validate(hists, args.min_samples)
    write_report(report, out.with_name(out.stem + ".validation"))
    print(json.dumps({"artifact": str(out), "rows": len(table.rows),
                      "validation": report["overall"], "stats": dict(stats)}))
    return 0
