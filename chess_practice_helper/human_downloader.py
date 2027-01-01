"""Find or download what the human-like hints need: the lc0 engine and the Maia weights.

* Maia weights (~1.3 MB each) come from the official CSSLab release and are stored in
  ~/.chess_practice_helper/maia.
* lc0 has official prebuilt binaries for Windows only (CPU builds, no GPU or admin rights needed); they are
  downloaded automatically. On macOS / Linux install it yourself (`brew install lc0`, your package manager, or
  build from source) and make sure `lc0` is on your PATH.
"""
import gzip
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

import config as C
from config import ENGINE_DIR

UA = {"User-Agent": "chess-practice-helper"}
LC0_RELEASES = "https://github.com/LeelaChessZero/lc0/releases"
PINNED_TAG = "v0.32.1"                                       # known-good fallback
MAIA_URL = "https://github.com/CSSLab/maia-chess/releases/download/v1.0/maia-{level}.pb.gz"
WEIGHTS_DIR = ENGINE_DIR.parent / "maia"
COMMON = ["/usr/games/lc0", "/usr/bin/lc0", "/usr/local/bin/lc0", "/opt/homebrew/bin/lc0"]
# CPU builds, fastest first; both run without a GPU, DLL dependencies are inside the zip
WINDOWS_VARIANTS = ["windows-cpu-dnnl", "windows-cpu-openblas"]


def _download(url, dest, progress, what):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
        total, done = int(r.headers.get("Content-Length") or 0), 0
        while chunk := r.read(1 << 16):
            f.write(chunk)
            done += len(chunk)
            if total:
                progress(f"Downloading {what}… {done * 100 // total}%")


# ------------------------------------------------------------------ Maia weights
def weights_ok(path):
    """A readable gzip that is not suspiciously small (a truncated download or an HTML error page)."""
    try:
        p = Path(path)
        if p.stat().st_size < 200_000:
            return False
        with gzip.open(p, "rb") as f:
            f.read(1024)
        return True
    except Exception:
        return False


def ensure_maia_weights(levels=C.MAIA_NEEDED, progress=print):
    """Make sure the Maia nets for `levels` are present; returns the directory."""
    WEIGHTS_DIR.mkdir(parents=True, exist_ok=True)
    for lv in levels:
        dest = WEIGHTS_DIR / f"maia-{lv}.pb.gz"
        if weights_ok(dest):
            continue
        tmp = dest.with_suffix(".part")
        _download(MAIA_URL.format(level=lv), tmp, progress, f"Maia {lv} network")
        if not weights_ok(tmp):
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"The downloaded Maia {lv} network is damaged – check your connection and retry.")
        tmp.replace(dest)
    return str(WEIGHTS_DIR)


# ------------------------------------------------------------------ lc0
def verify_lc0(path, weights=None):
    """True if the binary starts and speaks UCI."""
    cmd = [str(path)] + ([f"--weights={weights}"] if weights else [])
    try:
        out = subprocess.run(cmd, input="uci\nquit\n", capture_output=True, text=True, timeout=30, **C.no_window()).stdout
        return "uciok" in out
    except Exception:
        return False


def _latest_tag():
    """Latest lc0 release tag via the /releases/latest redirect (the REST API is rate-limited to 60/h)."""
    try:
        req = urllib.request.Request(f"{LC0_RELEASES}/latest", headers=UA)
        with urllib.request.urlopen(req, timeout=30) as r:
            tag = r.geturl().rstrip("/").rsplit("/", 1)[-1]
        if tag.startswith("v") and tag[1:2].isdigit():
            return tag
    except Exception:
        pass
    return PINNED_TAG


def _find_exe(root):
    name = "lc0.exe" if sys.platform.startswith("win") else "lc0"
    return next((p for p in Path(root).rglob(name) if p.is_file()), None)


def _install_windows(tag, variant, progress):
    target = ENGINE_DIR / "lc0" / f"{tag}-{variant}"
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    url = f"{LC0_RELEASES}/download/{tag}/lc0-{tag}-{variant}.zip"
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "lc0.zip"
        _download(url, archive, progress, f"lc0 ({variant})")
        with zipfile.ZipFile(archive) as z:
            z.extractall(target)
    return _find_exe(target)


def ensure_lc0(saved="", weights=None, progress=print):
    """Return a working lc0 path: saved -> PATH/common dirs -> earlier download -> (Windows) download."""
    for cand in (saved, shutil.which("lc0"), *COMMON):
        if cand and Path(cand).exists() and verify_lc0(cand, weights):
            return str(cand)
    local_root = ENGINE_DIR / "lc0"
    if local_root.exists():
        for exe in sorted(local_root.glob("*")):
            e = _find_exe(exe)
            if e and verify_lc0(e, weights):
                return str(e)
    if not sys.platform.startswith("win"):
        raise RuntimeError("lc0 isn't installed. Install it (macOS: `brew install lc0`; Linux: your package manager "
                           "or build from https://github.com/LeelaChessZero/lc0) so that `lc0` is on your PATH, "
                           "then switch the option on again.")
    progress("Looking up the latest lc0 release…")
    tag = _latest_tag()
    for tg in dict.fromkeys((tag, PINNED_TAG)):
        for variant in WINDOWS_VARIANTS:
            try:
                exe = _install_windows(tg, variant, progress)
            except Exception:
                continue
            if exe:
                exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
                if verify_lc0(exe, weights):
                    return str(exe)
    raise RuntimeError("Could not download a working lc0 build. Download lc0 from "
                       "github.com/LeelaChessZero/lc0/releases (a windows-cpu zip), unzip it and put the folder on PATH.")


def ensure_human(saved_lc0="", progress=print):
    """-> (lc0 path, weights dir). Weights first so lc0 can be test-started with a real network."""
    wdir = ensure_maia_weights(progress=progress)
    return ensure_lc0(saved_lc0, str(Path(wdir) / f"maia-{C.MAIA_NEEDED[0]}.pb.gz"), progress), wdir


if __name__ == "__main__":
    print(ensure_human())
