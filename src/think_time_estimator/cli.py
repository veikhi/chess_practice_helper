"""Command line and JSON-Lines IPC. stdout carries only results; logs go to stderr."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .estimator import BOOK_LINES, EstimateRequest, build_book, estimate_think_time
from .table import ThinkTimeTable

PROTOCOL = 1
MAX_LINE = 1_000_000


def find_table(explicit: str | None = None) -> ThinkTimeTable:
    """--table, then TT_TABLE, then PyInstaller bundle, exe folder, package data."""
    explicit = explicit or os.environ.get("TT_TABLE")
    if explicit:
        return ThinkTimeTable.load(explicit)  # a bad explicit path is an error
    roots = []
    if hasattr(sys, "_MEIPASS"):
        roots += [Path(sys._MEIPASS), Path(sys._MEIPASS) / "think_time_estimator"]
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).parent)
    roots.append(Path(__file__).parent / "data")
    for root in roots:
        for name in ("think_time_table.json", "think_time_table.npz"):
            if (root / name).is_file():
                return ThinkTimeTable.load(root / name)
    print("warning: no mined table found, using unmeasured built-in prior", file=sys.stderr)
    return ThinkTimeTable.builtin_prior()


def handle(data, table: ThinkTimeTable, book=None) -> dict:
    """One request object -> one response object. Never raises."""
    rid = data.get("id") if isinstance(data, dict) else None
    try:
        if not isinstance(data, dict):
            raise ValueError("request must be a JSON object")
        payload = {k: v for k, v in data.items() if k != "id"}
        result = estimate_think_time(EstimateRequest.from_dict(payload), table, book)
        return {"id": rid, "ok": True, "result": result.to_dict()}
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        return {"id": rid, "ok": False, "error": {"code": "bad_request", "message": str(exc)}}
    except Exception as exc:  # keep the server alive
        return {"id": rid, "ok": False, "error": {"code": "internal", "message": str(exc)}}


def serve(table: ThinkTimeTable, book=None, stdin=None, stdout=None) -> int:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout

    def send(obj):
        stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
        stdout.flush()

    send({"event": "ready", "protocol": PROTOCOL, "version": __version__,
          "table_source": table.meta.get("source"), "table_checksum": table.checksum})
    while line := stdin.readline(MAX_LINE + 1):
        if len(line) > MAX_LINE:
            while line and not line.endswith("\n"):
                line = stdin.readline(MAX_LINE)
            send({"id": None, "ok": False,
                  "error": {"code": "too_large", "message": "line too long"}})
            continue
        line = line.strip().lstrip("\ufeff")
        if not line:
            continue
        try:
            data = json.loads(line)
        except (json.JSONDecodeError, RecursionError) as exc:
            send({"id": None, "ok": False, "error": {"code": "bad_json", "message": str(exc)}})
            continue
        cmd = data.get("cmd") if isinstance(data, dict) else None
        if cmd == "shutdown":
            break
        if cmd == "ping":
            send({"id": data.get("id"), "ok": True, "result": "pong"})
        else:
            send(handle(data, table, book))
    return 0


def _add_predict(p: argparse.ArgumentParser) -> None:
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--json", help="one request as a JSON string")
    source.add_argument("--json-file", help="one request from a file (avoids shell quoting)")
    source.add_argument("--stdin", action="store_true", help="JSON-Lines server loop")
    p.add_argument("--table")
    p.add_argument("--book")


def _run_predict(args) -> int:
    table = find_table(args.table)
    book = None
    if args.book:
        extra = Path(args.book).read_text(encoding="utf-8").splitlines()
        book = build_book([*BOOK_LINES, *extra])
    if args.stdin:
        for stream in (sys.stdin, sys.stdout):
            stream.reconfigure(encoding="utf-8")
        return serve(table, book)
    text = args.json if args.json is not None else Path(args.json_file).read_text("utf-8-sig")
    try:
        response = handle(json.loads(text), table, book)
    except json.JSONDecodeError as exc:
        response = {"id": None, "ok": False, "error": {"code": "bad_json", "message": str(exc)}}
    print(json.dumps(response))
    return 0 if response["ok"] else 2


def _add_mine(p):
    from .mine import add_arguments
    add_arguments(p)


def _add_validate(p):
    p.add_argument("stats", help="*.stats.npz written by mine")
    p.add_argument("--min-samples", type=int, default=200)
    p.add_argument("--out", help="report path without extension")


def _run_validate(args) -> int:
    from .mine import load_stats, report_markdown, validate, write_report
    report = validate(load_stats(args.stats), args.min_samples)
    if args.out:
        write_report(report, Path(args.out))
    print(report_markdown(report))
    return 0 if report["overall"] != "fail" else 3


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(prog="tt", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    _add_predict(sub.add_parser("predict"))
    _add_validate(sub.add_parser("validate"))
    mine = sub.add_parser("mine")
    if argv[:1] == ["mine"]:   # import mining dependencies only when needed
        _add_mine(mine)
    collect = sub.add_parser("collect", help="gather PGN for mine (uses the network)")
    if argv[:1] == ["collect"]:
        try:
            from .collect import add_arguments
        except ImportError as exc:    # excluded from the frozen runtime exe
            print(f"error: collect is unavailable in this build ({exc})", file=sys.stderr)
            return 1
        add_arguments(collect)
    init = sub.add_parser("init-prior", help="write the unmined placeholder artifact")
    init.add_argument("out")
    args = parser.parse_args(argv)
    try:
        if args.command == "predict":
            return _run_predict(args)
        if args.command == "validate":
            return _run_validate(args)
        if args.command == "mine":
            from .mine import run
            return run(args)
        if args.command == "collect":
            from .collect import run as run_collect
            return run_collect(args)
        ThinkTimeTable.builtin_prior().save(args.out)
        return 0
    except (OSError, ValueError, ImportError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def main_mine() -> int:
    return main(["mine", *sys.argv[1:]])


def main_collect() -> int:
    return main(["collect", *sys.argv[1:]])


def main_predict() -> int:
    return main(["predict", *sys.argv[1:]])


def main_validate() -> int:
    return main(["validate", *sys.argv[1:]])


if __name__ == "__main__":
    raise SystemExit(main())
