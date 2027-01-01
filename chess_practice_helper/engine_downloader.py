"""Find a UCI engine on this machine, or download the latest official Stockfish build."""
import json
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from config import ENGINE_DIR, no_window

API = "https://api.github.com/repos/official-stockfish/Stockfish/releases/latest"
UA = {"User-Agent": "chess-practice-helper"}
COMMON = ["/usr/games/stockfish", "/usr/bin/stockfish", "/usr/local/bin/stockfish",
          "/opt/homebrew/bin/stockfish"]


def _stems():
    """Release asset names (no extension) for this machine: new 'universal' builds first,
    then the older per-CPU naming (fastest first) for older releases."""
    arm = platform.machine().lower() in ("arm64", "aarch64")
    if sys.platform.startswith("win"):
        osn, old = "windows", ["windows-armv8"] if arm else ["windows-x86-64-avx2", "windows-x86-64-sse41-popcnt", "windows-x86-64"]
    elif sys.platform == "darwin":
        return ["stockfish-macos-universal", "stockfish-macos-m1-apple-silicon"] if arm else \
               ["stockfish-macos-universal", "stockfish-macos-x86-64-avx2", "stockfish-macos-x86-64-sse41-popcnt", "stockfish-macos-x86-64"]
    else:
        osn, old = "linux", [] if arm else ["ubuntu-x86-64-avx2", "ubuntu-x86-64-sse41-popcnt", "ubuntu-x86-64"]
    new = f"stockfish-{osn}-{'arm64' if arm else 'x86-64'}-universal"
    return [new] + [f"stockfish-{o}" for o in old]


def verify(path):
    """True if the binary starts, speaks UCI AND can actually search. (Answering `uci` isn't enough: a
    build compiled for CPU features this machine lacks can start fine and crash on the first search.)"""
    try:
        import chess
        import chess.engine
        eng = chess.engine.SimpleEngine.popen_uci(str(path), timeout=20, **no_window())
        try:
            eng.analyse(chess.Board(), chess.engine.Limit(depth=4))
        finally:
            try:
                eng.close()
            except Exception:
                pass
        return True
    except Exception:
        return False


def _binary_in(root):
    best = None
    for p in Path(root).rglob("*"):
        n = p.name.lower()
        if p.is_file() and n.startswith("stockfish") and not n.endswith(
                (".txt", ".md", ".zip", ".tar", ".gz", ".nnue", ".sh")):
            if best is None or p.stat().st_size > best.stat().st_size:
                best = p
    return best


def _download(url, dest, progress):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
        total, done = int(r.headers.get("Content-Length") or 0), 0
        while chunk := r.read(1 << 16):
            f.write(chunk)
            done += len(chunk)
            if total:
                progress(f"Downloading engine… {done * 100 // total}%")


def _install(url, stem, progress):
    target = ENGINE_DIR / stem
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / url.rsplit("/", 1)[-1]
        _download(url, archive, progress)
        if archive.suffix == ".zip":
            with zipfile.ZipFile(archive) as z:
                z.extractall(target)
        else:
            with tarfile.open(archive) as t:
                try:
                    t.extractall(target, filter="data")
                except TypeError:          # Python < 3.12
                    t.extractall(target)
    exe = _binary_in(target)
    if exe:
        exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return exe


def ensure_engine(saved="", progress=print):
    """Return a working engine path: saved -> PATH/common dirs -> previous download -> download."""
    for cand in (saved, shutil.which("stockfish"), *COMMON):
        if cand and Path(cand).exists() and verify(cand):
            return str(cand)
    if ENGINE_DIR.exists():
        local = _binary_in(ENGINE_DIR)
        if local and verify(local):
            return str(local)
    stems = _stems()
    if not stems:
        raise RuntimeError("No prebuilt Stockfish for this platform. Install one "
                           "(e.g. `sudo apt install stockfish`) and restart.")
    progress("Looking up the latest Stockfish release…")
    try:                                    # API is rate-limited (60/h unauthenticated)
        req = urllib.request.Request(API, headers=UA)
        with urllib.request.urlopen(req, timeout=30) as r:
            assets = {a["name"]: a["browser_download_url"] for a in json.load(r)["assets"]}
    except Exception:                       # fall back to guessing the stable "latest" URLs
        base = "https://github.com/official-stockfish/Stockfish/releases/latest/download/"
        assets = {s + e: base + s + e for s in stems for e in (".zip", ".tar")}
    pinned = "https://github.com/official-stockfish/Stockfish/releases/download/sf_18/"   # known-good fallback
    attempts = [(st, assets.get(st + e)) for st in stems for e in (".zip", ".tar", ".tar.gz")]
    attempts += [(st, pinned + st + e) for st in stems for e in (".zip", ".tar")]
    for stem, url in attempts:              # newest/fastest first; fall back if missing or CPU-incompatible
        if not url:
            continue
        try:
            exe = _install(url, stem, progress)
        except Exception:
            continue
        if exe and verify(exe):
            return str(exe)
    raise RuntimeError("Could not download a compatible Stockfish build. Install Stockfish "
                       "manually and make sure `stockfish` is on your PATH.")


if __name__ == "__main__":
    print(ensure_engine())
