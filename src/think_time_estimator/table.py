"""Distilled think-time artifact: schema, checksum, JSON/NPZ I/O and bin fallback."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import numpy as np

SCHEMA_VERSION = 1
FORMAT = "think_time_table"
FIELDS = ("n", "p25", "p50", "p75", "p90", "p50_sec", "p50_net_sec")
TC_BUCKETS = ("bullet", "blitz", "rapid", "classical")
RATING_BANDS = ("1000-1200", "1200-1400", "1400-1600", "1600-1800", "1800+")
MAX_ARTIFACT_BYTES = 5 * 1024 * 1024

# Hand-set guesses used ONLY when no mined bin qualifies. They are not measured data.
_PRIOR_MEDIAN = {"book": 0.008, "easy": 0.012, "endgame": 0.020, "unclassified": 0.025,
                 "branching": 0.035, "critical": 0.045, "clock_pressure": 0.090}


class TableError(ValueError):
    """Artifact is missing fields, has the wrong version or fails its checksum."""


def make_key(tc: str, band: str, phase: str, bucket: str) -> str:
    return f"{tc}|{band}|{phase}|{bucket}"


def prior_row(bucket: str) -> dict:
    m = _PRIOR_MEDIAN.get(bucket, _PRIOR_MEDIAN["unclassified"])
    return {"n": 0, "p25": m * 0.5, "p50": m, "p75": m * 2.0, "p90": m * 3.5,
            "p50_sec": None, "p50_net_sec": None}


def _normalise_row(row: dict) -> dict:
    out = {"n": int(row["n"])}
    for f in FIELDS[1:]:
        value = row.get(f)
        out[f] = None if value is None or value != value else float(value)
    if any(out[f] is None for f in ("p25", "p50", "p75", "p90")):
        raise TableError("row is missing a quantile")
    if not 0 <= out["p25"] <= out["p50"] <= out["p75"] <= out["p90"]:
        raise TableError(f"quantiles are not ordered: {out}")
    return out


class ThinkTimeTable:
    def __init__(self, rows: dict | None = None, min_samples: int = 200, meta: dict | None = None):
        self.rows = {k: _normalise_row(v) for k, v in (rows or {}).items()}
        self.min_samples = int(min_samples)
        self.meta = dict(meta or {})

    @classmethod
    def builtin_prior(cls) -> "ThinkTimeTable":
        return cls(meta={"source": "builtin_prior_unmined"})

    @property
    def checksum(self) -> str:
        payload = {"schema_version": SCHEMA_VERSION, "min_samples": self.min_samples,
                   "rows": self.rows, "meta": self.meta}
        blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()

    def lookup(self, tc: str, band: str, phase: str, bucket: str) -> tuple[dict, str, int]:
        """Return (row, level_name, level_index). Never crosses time controls."""
        if bucket == "clock_pressure":
            levels = [("tc+band+bucket", (tc, band, "any", bucket)),
                      ("tc+bucket", (tc, "any", "any", bucket))]
        else:
            levels = []
            if bucket != "unclassified":
                levels += [("exact", (tc, band, phase, bucket)),
                           ("tc+band+bucket", (tc, band, "any", bucket)),
                           ("tc+phase+bucket", (tc, "any", phase, bucket)),
                           ("tc+bucket", (tc, "any", "any", bucket))]
            levels += [("tc+band+phase", (tc, band, phase, "any")),
                       ("tc+band", (tc, band, "any", "any")),
                       ("tc", (tc, "any", "any", "any"))]
        for index, (name, parts) in enumerate(levels):
            row = self.rows.get(make_key(*parts))
            if row and row["n"] >= self.min_samples:
                return row, name, index
        return prior_row(bucket), "builtin_prior", len(levels)

    # ---- persistence -----------------------------------------------------
    def save(self, path: str | os.PathLike) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        header = {"format": FORMAT, "schema_version": SCHEMA_VERSION,
                  "min_samples": self.min_samples, "meta": self.meta, "checksum": self.checksum}
        tmp = path.with_name(path.name + ".tmp")
        if path.suffix.lower() == ".npz":
            keys = sorted(self.rows)
            values = np.array([[np.nan if self.rows[k][f] is None else self.rows[k][f]
                                for f in FIELDS] for k in keys], dtype=np.float64)
            with open(tmp, "wb") as fh:
                np.savez_compressed(fh, keys=np.array(keys, dtype=np.str_),
                                    values=values.reshape(len(keys), len(FIELDS)),
                                    header=np.array(json.dumps(header)))
        else:
            tmp.write_text(json.dumps({**header, "rows": self.rows}, sort_keys=True,
                                      separators=(",", ":")), encoding="utf-8")
        if tmp.stat().st_size > MAX_ARTIFACT_BYTES:
            tmp.unlink()
            raise TableError("artifact exceeds 5 MB")
        os.replace(tmp, path)
        return path

    @classmethod
    def load(cls, path: str | os.PathLike) -> "ThinkTimeTable":
        path = Path(path)
        try:
            if path.suffix.lower() == ".npz":
                with np.load(path, allow_pickle=False) as z:
                    header = json.loads(str(z["header"]))
                    rows = {str(k): dict(zip(FIELDS, map(float, v)))
                            for k, v in zip(z["keys"], z["values"])}
            else:
                header = json.loads(path.read_text(encoding="utf-8"))
                rows = header["rows"]
            if header.get("format") != FORMAT:
                raise TableError("not a think_time_table artifact")
            if header.get("schema_version") != SCHEMA_VERSION:
                raise TableError(f"unsupported schema_version {header.get('schema_version')}")
            table = cls(rows, header["min_samples"], header.get("meta"))
        except TableError:
            raise
        except Exception as exc:
            raise TableError(f"cannot read artifact {path}: {exc}") from exc
        if table.checksum != header.get("checksum"):
            raise TableError("checksum mismatch: artifact is corrupt or was edited")
        return table
