#!/usr/bin/env bash
# One-shot dev/test environment for the chess helper (Linux, e.g. a sandbox or CI). Needs network access.
#   bash dev/setup_sandbox.sh        # install everything, then run the whole test-suite
set -e
cd "$(dirname "$0")/.."
pip install -r requirements.txt pytest pytest-timeout --break-system-packages
# Qt needs a few system libraries even for the offscreen platform (best effort)
(apt-get install -y --no-install-recommends libegl1 libgl1 libxkbcommon0 libdbus-1-3 libfontconfig1 libglib2.0-0 >/dev/null 2>&1) || true
# A real Stockfish, from the distro or from GitHub (engine_downloader.py)
command -v stockfish >/dev/null || (apt-get install -y stockfish >/dev/null 2>&1) || python3 engine_downloader.py
# lc0 (for the Maia tests) has no apt/pip package everywhere; those tests skip if `lc0` isn't on PATH.
(apt-get install -y lc0 >/dev/null 2>&1) || true
export QT_QPA_PLATFORM=offscreen
python3 -m pytest tests -q --timeout=120
