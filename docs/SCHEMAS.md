# Data contracts (schema_version 1, IPC protocol 1)

## Table artifact: `think_time_table.json`

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "type": "object",
  "required": ["format", "schema_version", "min_samples", "meta", "checksum", "rows"],
  "properties": {
    "format": {"const": "think_time_table"},
    "schema_version": {"const": 1},
    "min_samples": {"type": "integer", "minimum": 0},
    "meta": {"type": "object"},
    "checksum": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
    "rows": {
      "type": "object",
      "propertyNames": {"pattern": "^(bullet|blitz|rapid|classical)\\|(1000-1200|1200-1400|1400-1600|1600-1800|1800\\+|any)\\|(opening|middlegame|endgame|unknown|any)\\|(book|easy|critical|branching|endgame|unclassified|clock_pressure|any)$"},
      "additionalProperties": {
        "type": "object",
        "required": ["n", "p25", "p50", "p75", "p90", "p50_sec", "p50_net_sec"],
        "properties": {
          "n": {"type": "integer", "minimum": 0},
          "p25": {"type": "number", "minimum": 0},
          "p50": {"type": "number", "minimum": 0},
          "p75": {"type": "number", "minimum": 0},
          "p90": {"type": "number", "minimum": 0},
          "p50_sec": {"type": ["number", "null"]},
          "p50_net_sec": {"type": ["number", "null"]}
        }
      }
    }
  }
}
```

- Key: `time_control|rating_band|phase|bucket`. `any` marks a marginal row.
- `p*` are fractions of the remaining clock before the move. `*_sec` are seconds;
  `net` is time spent minus increment and can be negative.
- `checksum`: SHA-256 of compact, key-sorted JSON of
  `{schema_version, min_samples, rows, meta}`. It detects corruption, not malicious edits.

## Table artifact: `.npz` (load with `allow_pickle=False`)

| array | dtype / shape | content |
|---|---|---|
| `keys` | unicode, (N,) | row keys as above |
| `values` | float64, (N, 7) | n, p25, p50, p75, p90, p50_sec, p50_net_sec (NaN = null) |
| `header` | unicode scalar | JSON: format, schema_version, min_samples, meta, checksum |

`*.stats.npz` (for `validate` only, do not ship): `keys`, `frac` (int64 histograms), `edges`.

## Request

All fields are optional except that one of `fen`, `moves` or `legal_moves` is required.
Unknown fields are rejected. `null` means omitted. Evals are from the **side to move**.

| field | type | notes |
|---|---|---|
| `id` | any | echoed (IPC only) |
| `fen` | string | |
| `moves` | [uci] | history from `fen` or the start position |
| `legal_moves` | [uci] | limited mode: only move count and policy are usable |
| `candidates` | [{move, cp} or {move, mate}] | mate > 0 means side to move mates. Send 3+ to detect `branching` |
| `policy` | {uci: 0..1} | sum <= 1 |
| `eval_cp` | number | used if no candidates |
| `prev_eval_cp` | number | eval before the opponent's last move |
| `last_capture_square` | "d5" | derived automatically from `moves` |
| `ply` | int | 1-based; derived from FEN counters or `moves` |
| `rating` / `rating_band` | number / string | default 1400-1600 |
| `time_control` | "180+2" | or `base_sec` + `increment_sec`, or `time_control_bucket` |
| `remaining_clock_sec` | number | enables `sec_range` |

## Response

```json
{"id": 7, "ok": true, "result": {
  "bucket": "easy", "label": "Forced or obvious move",
  "pct_range": [0.006, 0.024], "median_pct": 0.012, "sec_range": [0.6, 2.4],
  "context_tags": ["phase:middlegame", "tension:low", "engine_lines", "no_human_policy"],
  "confidence": 0.17, "fallback_used": "builtin_prior", "samples": 0,
  "time_control_bucket": "blitz", "rating_band": "1400-1600",
  "reason": "single available recapture"}}
```

`bucket`: book, easy, critical, branching, endgame, unclassified.
`fallback_used`: null (exact), `tc+band+bucket`, `tc+phase+bucket`, `tc+bucket`,
`tc+band+phase`, `tc+band`, `tc`, `builtin_prior`.
`confidence` is a heuristic ranking from 0 to 1, not a calibrated probability.

Error: `{"id": 7, "ok": false, "error": {"code": "bad_request", "message": "..."}}`.
Codes: `bad_json`, `bad_request`, `too_large`, `internal`.

## stdin/stdout protocol (`predict --stdin`)

UTF-8, one JSON object per line, one response per request, in order.

1. Server: `{"event":"ready","protocol":1,"version":"...","table_source":"mined","table_checksum":"..."}`
2. Client: a request, `{"cmd":"ping","id":1}`, or `{"cmd":"shutdown"}` (EOF also exits).
3. Logs and warnings go to stderr only. A host that pipes stderr must drain it.

## Mining records (`--records`, JSONL)

`game_id, ply, fen, played_move, time_spent_sec, increment_adjusted_sec,
remaining_clock_sec, base_sec, increment_sec, time_control_bucket, rating_band,
phase, bucket, clock_pressure, fraction_of_remaining_clock`
