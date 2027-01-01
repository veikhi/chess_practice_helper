"""Collect clock-annotated games for `tt-mine` from the Lichess API and local PGN.

This is the only module that touches the network. Nothing in the runtime imports it.

Crash safety: games are buffered, appended to the output, and only then committed to
a SQLite state file together with the output size. `--resume` truncates the output to
that size, so an interrupted run leaves no duplicates or half-written games.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import io
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import islice
from pathlib import Path

import chess.pgn

from . import __version__
from .estimator import parse_time_control, tc_bucket
from .mine import iter_raw_games, open_pgn, reject_reason
from .table import TC_BUCKETS

API = "https://lichess.org"
USER_AGENT = f"chess-think-time-estimator/{__version__}"
ID_BATCH = 300            # API limit for /api/games/export/_ids
CHECKPOINT_EVERY = 50
EXPORT_PARAMS = {"clocks": "true", "evals": "true", "opening": "true",
                 "moves": "true", "tags": "true", "pgnInJson": "true"}
_SITE = re.compile(r"lichess\.org/([A-Za-z0-9]{8})")
_ID = re.compile(r"(?:.*lichess\.org/)?([A-Za-z0-9]{8})(?:[A-Za-z0-9]{4})?(?:[/#?].*)?")
_USER = re.compile(r"[A-Za-z0-9_-]{2,30}")


class CollectError(ValueError):
    """Fatal problem: bad configuration, authentication, or retries exhausted."""


class NotFound(CollectError):
    pass


class Retryable(Exception):
    def __init__(self, message: str, status: int | None = None, retry_after: float = 0):
        super().__init__(message)
        self.status, self.retry_after = status, retry_after


@dataclass
class Config:
    out: Path
    users: list[str] = field(default_factory=list)
    ids: list[str] = field(default_factory=list)
    inputs: list[Path] = field(default_factory=list)
    time_controls: tuple[str, ...] = ()
    min_rating: int | None = None
    max_rating: int | None = None
    rated_only: bool = False
    since_ms: int | None = None
    until_ms: int | None = None
    max_games: int | None = None
    per_user: int | None = None
    max_scan: int = 5000
    page_size: int = 100
    delay: float = 1.5
    max_retries: int = 6
    timeout: float = 60.0
    resume: bool = False

    def fingerprint(self) -> str:
        """Filters that must not change between resumed runs (quotas may)."""
        return json.dumps([sorted(self.time_controls), self.min_rating, self.max_rating,
                           self.rated_only, self.since_ms, self.until_ms])


class Client:
    """One request at a time, with a minimum gap between requests."""

    def __init__(self, cfg: Config, opener=None, sleep=time.sleep,
                 clock=time.monotonic, token: str | None = None):
        self.cfg, self.sleep, self.clock, self.token = cfg, sleep, clock, token
        self.opener = opener or urllib.request.urlopen
        self.last_end: float | None = None
        self.requests = 0

    def lines(self, path: str, params: dict, body: str | None = None):
        """Yield decoded NDJSON objects from one request."""
        if self.last_end is not None:
            wait = self.cfg.delay - (self.clock() - self.last_end)
            if wait > 0:
                self.sleep(wait)
        url = f"{API}{path}?{urllib.parse.urlencode(params)}"
        request = urllib.request.Request(
            url, data=None if body is None else body.encode(),
            headers={"User-Agent": USER_AGENT, "Accept": "application/x-ndjson"})
        if body is not None:
            request.add_header("Content-Type", "text/plain")
        if self.token:  # not forwarded if the server redirects elsewhere
            request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        self.requests += 1
        try:
            with self.opener(request, timeout=self.cfg.timeout) as response:
                for raw in response:
                    if raw.strip():   # blank lines are keep-alives
                        yield json.loads(raw)
        except urllib.error.HTTPError as exc:
            if exc.code == 429 or exc.code >= 500:
                header = (exc.headers or {}).get("Retry-After", "")
                raise Retryable(f"HTTP {exc.code}", exc.code,
                                float(header) if header.isdigit() else 0) from exc
            if exc.code == 404:
                raise NotFound(f"not found: {path}") from exc
            raise CollectError(f"HTTP {exc.code} for {path}"
                               + (" (check LICHESS_API_TOKEN)" if exc.code == 401 else "")) from exc
        except (urllib.error.URLError, http.client.HTTPException, OSError,
                json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise Retryable(f"interrupted: {exc}") from exc
        finally:
            self.last_end = self.clock()

    def backoff(self, error: Retryable, attempt: int) -> None:
        if attempt > self.cfg.max_retries:
            raise CollectError(f"giving up after {self.cfg.max_retries} retries: {error}")
        # Lichess asks for at least a full minute after a 429.
        base = 60 if error.status == 429 else 2
        wait = max(error.retry_after, min(base * 2 ** (attempt - 1), 900))
        print(f"{error}; retry {attempt} in {wait:.0f}s", file=sys.stderr)
        self.sleep(wait)


def game_datetime_ms(headers: dict) -> int | None:
    date = headers.get("UTCDate") or headers.get("Date", "")
    try:
        stamp = datetime.strptime(f"{date} {headers.get('UTCTime', '00:00:00')}",
                                  "%Y.%m.%d %H:%M:%S")
    except ValueError:
        return None
    return int(stamp.replace(tzinfo=timezone.utc).timestamp() * 1000)


def clocked_game(movetext: str):
    """Return (game, None) if every move has a clock, else (None, reason)."""
    if "%clk" not in movetext:
        return None, "no_clock"
    game = chess.pgn.read_game(io.StringIO(movetext))
    if game is None or game.errors or not game.variations:
        return None, "corrupt"
    if any(node.clock() is None for node in game.mainline()):
        return None, "incomplete_clocks"
    return game, None


def filter_reason(cfg: Config, headers: dict, movetext: str, rated: bool | None) -> str | None:
    reason = reject_reason(headers, movetext)   # same rules as the miner
    if reason:
        return reason
    if rated is None:
        rated = headers.get("Event", "").startswith("Rated")
    if cfg.rated_only and not rated:
        return "unrated"
    if cfg.time_controls and \
            tc_bucket(*parse_time_control(headers["TimeControl"])) not in cfg.time_controls:
        return "time_control"
    ratings = (int(headers["WhiteElo"]), int(headers["BlackElo"]))
    if (cfg.min_rating is not None and min(ratings) < cfg.min_rating) or \
            (cfg.max_rating is not None and max(ratings) > cfg.max_rating):
        return "rating_range"
    if cfg.since_ms is not None or cfg.until_ms is not None:
        stamp = game_datetime_ms(headers)
        if stamp is None:
            return "missing_date"
        if (cfg.since_ms is not None and stamp < cfg.since_ms) or \
                (cfg.until_ms is not None and stamp > cfg.until_ms):
            return "date_range"
    return None


class Store:
    """Output file plus the SQLite state that describes exactly what is in it."""

    def __init__(self, cfg: Config):
        self.out = cfg.out
        self.state_path = cfg.out.with_name(cfg.out.name + ".state.sqlite")
        existing = self.state_path.exists()
        if cfg.resume and not existing:
            if cfg.out.exists():
                raise CollectError(f"cannot resume: {cfg.out} exists but has no state file")
        elif not cfg.resume and (existing or cfg.out.exists()):
            raise CollectError(f"{cfg.out} or its state exists; use --resume or another --out")
        self.compressor = None
        if cfg.out.name.endswith(".zst"):
            import zstandard
            self.compressor = zstandard.ZstdCompressor(level=9)
        cfg.out.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.state_path)
        self.db.executescript(
            "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);"
            "CREATE TABLE IF NOT EXISTS seen(key TEXT PRIMARY KEY);"
            "CREATE TABLE IF NOT EXISTS source(name TEXT PRIMARY KEY, cursor INTEGER,"
            " scanned INTEGER DEFAULT 0, accepted INTEGER DEFAULT 0, done INTEGER DEFAULT 0);")
        saved = self._get("fingerprint")
        if saved and saved != cfg.fingerprint():
            self.db.close()
            raise CollectError("filters differ from the run being resumed")
        size = int(self._get("size") or 0)
        actual = cfg.out.stat().st_size if cfg.out.exists() else 0
        if actual < size:
            self.db.close()
            raise CollectError("output is shorter than the state records; it was changed")
        with open(cfg.out, "ab") as fh:
            fh.truncate(size)          # drop anything written after the last commit
        self.counts = Counter(json.loads(self._get("counts") or "{}"))
        self.skipped = Counter(json.loads(self._get("skipped") or "{}"))
        self.buffer: list[str] = []
        self._set("fingerprint", cfg.fingerprint())
        self.db.commit()

    def _get(self, key):
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def _set(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, str(value)))

    def first_sighting(self, key: str) -> bool:
        return self.db.execute("INSERT OR IGNORE INTO seen VALUES(?)", (key,)).rowcount == 1

    def has(self, key: str) -> bool:
        return self.db.execute("SELECT 1 FROM seen WHERE key=?", (key,)).fetchone() is not None

    def source(self, name: str) -> dict:
        self.db.execute("INSERT OR IGNORE INTO source(name) VALUES(?)", (name,))
        row = self.db.execute("SELECT cursor, scanned, accepted, done FROM source WHERE name=?",
                              (name,)).fetchone()
        return dict(zip(("cursor", "scanned", "accepted", "done"), row))

    def save_source(self, name: str, s: dict) -> None:
        self.db.execute("UPDATE source SET cursor=?, scanned=?, accepted=?, done=? WHERE name=?",
                        (s["cursor"], s["scanned"], s["accepted"], s["done"], name))

    def commit(self) -> None:
        if self.buffer:
            data = "".join(self.buffer).encode("utf-8")
            if self.compressor:          # one complete frame per checkpoint
                data = self.compressor.compress(data)
            with open(self.out, "ab") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            self.buffer = []
        self._set("size", self.out.stat().st_size)
        self._set("counts", json.dumps(self.counts))
        self._set("skipped", json.dumps(self.skipped))
        self.db.commit()


class Collector:
    def __init__(self, cfg: Config, client: Client | None = None):
        self.cfg = cfg
        self.client = client or Client(cfg, token=os.environ.get("LICHESS_API_TOKEN"))
        self.store = Store(cfg)
        self.failed: dict[str, str] = {}

    def full(self) -> bool:
        return self.cfg.max_games is not None and \
            self.store.counts["written"] >= self.cfg.max_games

    def offer(self, headers: dict, movetext: str, rated: bool | None = None) -> bool:
        """Deduplicate, validate and filter one game. True if accepted."""
        store = self.store
        store.counts["fetched"] += 1
        match = _SITE.search(headers.get("Site", ""))
        if match and not store.first_sighting(match[1]):
            store.counts["deduplicated"] += 1
            return False
        game, reason = clocked_game(movetext)
        if game:
            store.counts["clock_valid"] += 1
            if not match:   # non-Lichess PGN: identity from players, date and moves
                ident = [headers.get(k, "") for k in
                         ("White", "Black", "Date", "UTCDate", "UTCTime", "Round")]
                ident += [move.uci() for move in game.mainline_moves()]
                if not store.first_sighting(hashlib.sha256("|".join(ident).encode()).hexdigest()):
                    store.counts["deduplicated"] += 1
                    return False
            reason = filter_reason(self.cfg, headers, movetext, rated)
        if reason:
            store.skipped[reason] += 1
            return False
        tags = "".join(f'[{k} "{v}"]\n' for k, v in headers.items())
        store.buffer.append(f"{tags}\n{movetext.strip()}\n\n")
        store.counts["written"] += 1
        if len(store.buffer) >= CHECKPOINT_EVERY:
            store.commit()
        return True

    def offer_json(self, item: dict) -> bool:
        parsed = list(iter_raw_games(str(item.get("pgn", "")).splitlines(keepends=True)))
        if len(parsed) != 1:
            self.store.counts["fetched"] += 1
            self.store.skipped["no_pgn"] += 1
            return False
        return self.offer(*parsed[0], rated=item.get("rated"))

    # ---- sources -------------------------------------------------------------
    def collect_local(self, path: Path) -> None:
        stat = path.stat()
        name = f"file:{path.resolve()}:{stat.st_size}:{stat.st_mtime_ns}"
        state = self.store.source(name)
        if state["done"] or self.full():
            return
        with open_pgn(str(path)) as stream:
            for headers, movetext in islice(iter_raw_games(stream), state["scanned"], None):
                if self.full():
                    break
                state["accepted"] += self.offer(headers, movetext)
                state["scanned"] += 1
                self.store.save_source(name, state)
            else:
                state["done"] = 1
        self.store.save_source(name, state)
        self.store.commit()

    def collect_user(self, user: str) -> None:
        cfg, store = self.cfg, self.store
        name = f"user:{user.lower()}"
        state = store.source(name)
        attempt = 0

        def satisfied():
            return (self.full() or state["scanned"] >= cfg.max_scan
                    or (cfg.per_user is not None and state["accepted"] >= cfg.per_user))

        while not state["done"] and not satisfied():
            want = min(cfg.page_size, cfg.max_scan - state["scanned"])
            params = {**EXPORT_PARAMS, "max": want, "sort": "dateDesc",
                      "perfType": ",".join(cfg.time_controls or TC_BUCKETS)}
            if cfg.rated_only:
                params["rated"] = "true"
            if cfg.since_ms is not None:
                params["since"] = cfg.since_ms
            # The cursor is just older than the oldest game already processed.
            until = state["cursor"] if state["cursor"] is not None else cfg.until_ms
            if until is not None:
                params["until"] = until
            received = 0
            stream = self.client.lines(f"/api/games/user/{urllib.parse.quote(user)}", params)
            try:
                for item in stream:
                    received += 1
                    attempt = 0
                    created = item.get("createdAt")
                    if not isinstance(created, int):
                        raise CollectError("response lacks createdAt; cannot paginate")
                    state["accepted"] += self.offer_json(item)
                    state["scanned"] += 1
                    state["cursor"] = created - 1
                    store.save_source(name, state)
                    if satisfied():
                        break
                else:
                    # Only a successful empty page proves the history is exhausted.
                    state["done"] = int(received == 0)
                    if cfg.since_ms is not None and state["cursor"] is not None \
                            and state["cursor"] < cfg.since_ms:
                        state["done"] = 1
            except Retryable as exc:
                store.commit()
                attempt += 1
                self.client.backoff(exc, attempt)
                continue
            finally:
                stream.close()
            store.save_source(name, state)
            store.commit()

    def collect_ids(self) -> None:
        store = self.store
        pending = [i for i in dict.fromkeys(self.cfg.ids)
                   if not store.has(i) and not store.has("asked:" + i)]
        attempt = 0
        while pending and not self.full():
            batch = pending[:ID_BATCH]
            stream = self.client.lines("/api/games/export/_ids", EXPORT_PARAMS, ",".join(batch))
            try:
                for item in stream:
                    if self.full():
                        break
                    self.offer_json(item)
                    attempt = 0
                else:
                    for game_id in batch:   # includes IDs the server did not return
                        if store.first_sighting("asked:" + game_id) and not store.has(game_id):
                            store.skipped["id_not_returned"] += 1
                    pending = pending[ID_BATCH:]
            except Retryable as exc:
                store.commit()
                pending = [i for i in pending if not store.has(i)]
                attempt += 1
                self.client.backoff(exc, attempt)
                continue
            finally:
                stream.close()
            store.commit()

    def run(self) -> dict:
        try:
            for path in expand_inputs(self.cfg.inputs, self.cfg.out):
                self.collect_local(path)
            if self.cfg.ids:
                self.collect_ids()
            for user in self.cfg.users:
                try:
                    self.collect_user(user)
                except NotFound as exc:
                    self.failed[user] = str(exc)
            self.store.commit()
            return self.summary()
        except CollectError as exc:        # keep progress and still report it
            self.failed["run"] = str(exc)
            self.store.commit()
            return self.summary()
        finally:
            self.store.db.close()   # uncommitted work is rolled back

    def summary(self) -> dict:
        c = self.store.counts
        status = "quota_reached" if self.full() else "incomplete" if self.failed else "complete"
        out = {"status": status, **{k: c[k] for k in
               ("fetched", "written", "deduplicated", "clock_valid")},
               "skipped": dict(self.store.skipped), "failed_sources": self.failed,
               "requests_this_run": self.client.requests, "output": str(self.cfg.out),
               "state": str(self.store.state_path)}
        self.cfg.out.with_name(self.cfg.out.name + ".summary.json").write_text(
            json.dumps(out, indent=2), encoding="utf-8")
        return out


# ---- command line -------------------------------------------------------------
def expand_inputs(inputs: list[Path], out: Path) -> list[Path]:
    files: list[Path] = []
    for path in inputs:
        if path.is_dir():
            files += sorted(p for p in path.rglob("*")
                            if p.name.lower().endswith((".pgn", ".pgn.zst")))
        elif path.is_file():
            files.append(path)
        else:
            raise CollectError(f"input not found: {path}")
    return [p for p in files if p.resolve() != out.resolve()]


def parse_timestamp(text: str, end_of_day: bool = False) -> int:
    """Epoch milliseconds, YYYY-MM-DD (UTC), or ISO 8601 date-time."""
    if text.isdigit():
        return int(text)
    stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    if end_of_day and len(text) == 10:
        stamp += timedelta(days=1, milliseconds=-1)
    return int(stamp.timestamp() * 1000)


def _values(direct: list[str], file: str | None) -> list[str]:
    text = list(direct)
    if file:
        text += [line.split("#")[0] for line in
                 Path(file).read_text(encoding="utf-8-sig").splitlines()]
    return [v for chunk in text for v in re.split(r"[,\s]+", chunk) if v]


def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("-o", "--out", required=True, help="file (.pgn/.pgn.zst) or directory")
    p.add_argument("--zst", action="store_true", help="compress when --out is a directory")
    p.add_argument("--user", action="append", default=[], help="repeatable or comma-separated")
    p.add_argument("--users-file")
    p.add_argument("--id", action="append", default=[], help="game ID or URL")
    p.add_argument("--ids-file")
    p.add_argument("--input", action="append", default=[], help="local PGN file or directory")
    p.add_argument("--tc", default="", help="e.g. blitz,rapid (default: all)")
    p.add_argument("--min-rating", type=int, help="both players at least this")
    p.add_argument("--max-rating", type=int, help="both players at most this")
    p.add_argument("--rated-only", action="store_true")
    p.add_argument("--since")
    p.add_argument("--until")
    p.add_argument("--max-games", type=int, help="total games in the output")
    p.add_argument("--per-user", type=int, help="accepted games per username")
    p.add_argument("--max-scan", type=int, default=5000, help="examined games per username")
    p.add_argument("--delay", type=float, default=1.5, help="seconds between requests")
    p.add_argument("--max-retries", type=int, default=6)
    p.add_argument("--resume", action="store_true")


def config_from_args(args: argparse.Namespace) -> Config:
    out = Path(args.out)
    if out.is_dir() or not out.name.endswith((".pgn", ".pgn.zst")):
        out = out / ("games.pgn.zst" if args.zst else "games.pgn")
    users = _values(args.user, args.users_file)
    bad = [u for u in users if not _USER.fullmatch(u)]
    ids, raw_ids = [], _values(args.id, args.ids_file)
    for value in raw_ids:
        match = _ID.fullmatch(value)
        ids.append(match[1]) if match else bad.append(value)
    if bad:
        raise CollectError(f"invalid username or game ID: {', '.join(bad[:5])}")
    if not (users or ids or args.input):
        raise CollectError("give at least one of --user, --id or --input")
    tcs = tuple(t.strip().lower() for t in args.tc.split(",") if t.strip())
    if set(tcs) - set(TC_BUCKETS):
        raise CollectError(f"--tc must be chosen from {', '.join(TC_BUCKETS)}")
    for name in ("max_games", "per_user", "max_scan"):
        if getattr(args, name) is not None and getattr(args, name) < 1:
            raise CollectError(f"--{name.replace('_', '-')} must be at least 1")
    if args.delay < 0:
        raise CollectError("--delay must not be negative")
    return Config(
        out=out, users=users, ids=ids, inputs=[Path(p) for p in args.input],
        time_controls=tcs, min_rating=args.min_rating, max_rating=args.max_rating,
        rated_only=args.rated_only,
        since_ms=parse_timestamp(args.since) if args.since else None,
        until_ms=parse_timestamp(args.until, True) if args.until else None,
        max_games=args.max_games, per_user=args.per_user, max_scan=args.max_scan,
        delay=args.delay, max_retries=args.max_retries, resume=args.resume)


def run(args: argparse.Namespace) -> int:
    try:
        summary = Collector(config_from_args(args)).run()
    except KeyboardInterrupt:
        print("interrupted; rerun with --resume", file=sys.stderr)
        return 130
    except sqlite3.Error as exc:
        raise CollectError(f"state file error: {exc}") from exc
    print(json.dumps(summary))
    return 4 if summary["status"] == "incomplete" else 0


if __name__ == "__main__":
    from .cli import main
    raise SystemExit(main(["collect", *sys.argv[1:]]))
