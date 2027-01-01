"""Optional V2: LightGBM quantile regressors from `tt-mine --records` output.

    python -m think_time_estimator.train_v2 records.jsonl.gz --out v2/

Compares held-out pinball loss with a V1-style lookup baseline. Adopt V2 only if it
wins clearly. Loads all records into memory, so sample with --max-rows.
Not wired into the runtime estimator.
"""
import argparse
import gzip
import json
import zlib
from pathlib import Path

import chess
import numpy as np

from .estimator import BUCKETS, UNCLASSIFIED, is_endgame
from .table import RATING_BANDS, TC_BUCKETS

QS = (0.25, 0.5, 0.75)
NAMES = ["tc", "band", "bucket", "ply", "legal", "captures", "in_check",
         "endgame", "log_remaining", "inc_ratio"]


def features(rec: dict) -> list[float]:
    board = chess.Board(rec["fen"])
    legal = list(board.legal_moves)
    return [TC_BUCKETS.index(rec["time_control_bucket"]),
            RATING_BANDS.index(rec["rating_band"]),
            [*BUCKETS, UNCLASSIFIED].index(rec["bucket"]),
            rec["ply"], len(legal), sum(map(board.is_capture, legal)), board.is_check(),
            is_endgame(board), np.log1p(rec["remaining_clock_sec"]),
            rec["increment_sec"] / max(rec["base_sec"], 1)]


def pinball(y, pred, q) -> float:
    d = y - pred
    return float(np.mean(np.maximum(q * d, (q - 1) * d)))


def main() -> None:
    import lightgbm as lgb
    ap = argparse.ArgumentParser()
    ap.add_argument("records")
    ap.add_argument("--out", default="v2")
    ap.add_argument("--max-rows", type=int, default=2_000_000)
    args = ap.parse_args()
    X, y, test = [], [], []
    opener = gzip.open if args.records.endswith(".gz") else open
    with opener(args.records, "rt", encoding="utf-8") as fh:
        for line in fh:
            rec = json.loads(line)
            if rec["clock_pressure"]:
                continue
            X.append(features(rec))
            y.append(rec["fraction_of_remaining_clock"])
            test.append(zlib.crc32(rec["game_id"].encode()) % 5 == 0)  # split by game
            if len(y) >= args.max_rows:
                break
    X, y, test = np.array(X, float), np.array(y), np.array(test)
    if test.all() or not test.any():
        raise SystemExit("not enough games for a train/test split")
    groups = {}
    for row, value in zip(X[~test], y[~test]):
        groups.setdefault(tuple(row[:3]), []).append(value)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    report = {}
    for q in QS:
        model = lgb.train({"objective": "quantile", "alpha": q, "num_leaves": 31,
                           "learning_rate": 0.05, "verbosity": -1},
                          lgb.Dataset(X[~test], y[~test], feature_name=NAMES,
                                      categorical_feature=["tc", "bucket"]),
                          num_boost_round=200)
        model.save_model(str(out / f"q{int(q * 100)}.txt"))
        table = {k: np.quantile(v, q) for k, v in groups.items()}
        fallback = np.quantile(y[~test], q)
        base = np.array([table.get(tuple(r[:3]), fallback) for r in X[test]])
        report[f"p{int(q * 100)}"] = {"v2": pinball(y[test], model.predict(X[test]), q),
                                      "lookup": pinball(y[test], base, q)}
    # Independent models can cross: sort the three predictions row-wise at inference.
    (out / "report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
