"""Shared settings, paths and tunable constants."""
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

VERSION = "1.1.0"            # shown in Settings; the update check compares it with the latest GitHub release
DEFAULT_UPDATE_REPO = ""      # "owner/name" of the GitHub repository that publishes releases (set in Settings)

APP_DIR = Path.home() / ".chess_practice_helper"
ENGINE_DIR = APP_DIR / "engine"
SETTINGS_FILE = APP_DIR / "settings.json"
TEMPLATE_FILE = APP_DIR / "templates.npz"

ELO_MIN, ELO_MAX = 1000, 1300

# ---------------------------------------------------------------- scanning
SQ = 48                   # square size (px) after the board crop is normalised
BOARD_PX = SQ * 8
SCAN_MS = 60              # screen scan interval (fast enough for bullet)
STABLE_SCANS = 2          # identical consecutive pictures required before the tracker looks at them

# ---------------------------------------------------------------- piece recognition (board_parser)
FG_THR = 70               # colour distance (sum of |dR|+|dG|+|dB|) from the square background that counts as "piece"
EDGE_IGNORE = 4           # px ring around each square that is ignored (overlay frames, grid lines)
BG_SPREAD = 60            # corner colours further apart than this -> background is not a smooth gradient
OCC_THR = 0.12            # fraction of the square centre that must be piece pixels
MIN_PIECE_FRAC = 0.45     # a piece's longest side must be at least this fraction of a square
                          # (rejects the small centred dots that sites draw for legal-move hints)
SHIFT_PX = 2              # shape matching tolerates this many px of misalignment in every direction
BLUR_SIGMA = 1.0          # silhouettes are softened before comparing, so sub-pixel jitter doesn't matter
MATCH_MAX = 0.060         # max mean-squared shape distance for a match; worse -> "unsure" square
MATCH_SURE = 0.008        # at or below this distance the match is accepted without a runner-up check
MATCH_RATIO = 0.75        # otherwise best / (best distance of any *other* piece type) must be below this
LUM_MARGIN = 0.07         # side (white/black) is decided from interior brightness; closer than this to the
                          # threshold -> the closest template of that shape decides instead
LEARN_MIN_DIST = 0.006    # self-improving recognition: a correctly read square this far from every known look is worth learning
LEARN_DEDUPE = 0.004      # ...unless a known look of that piece is closer than this (already represented)
LEARN_LUM_TOL = 0.08      # a learned look's colour is trusted only on a square this close in brightness to where it was learned
LEARN_CAP = 6             # at most this many learned looks per piece type and colour
ONLY_MOVE_CP = 150          # the best move beats the second best by this much -> it's an 'only move' (shown as '!')
IDLE_THROTTLE = True      # slow the scan down while the board hasn't changed (Settings)
IDLE_AFTER_S = 3.0        # ...after this many seconds without any change on the board
IDLE_DIFF = 0.05          # mean per-channel change that counts as 'the board changed' (ignores capture noise)
IDLE_MS = 200             # ...to one scan per this many ms; the first change snaps back to SCAN_MS
LEARN_ENABLED = True      # learn new piece looks while playing (Settings)
LUM_FRAC = 0.35           # brightness within this fraction of a piece type's white/black half-gap from its threshold is 'too close to call'
SIDE_TIE = 0.02           # brightness can't tell white from black AND the shapes differ by less than this -> report 'unsure', don't guess
MAX_UNSURE = 6            # more unrecognised-but-occupied squares than this = real misread, don't hide it
TILE_DIFF = 1.0           # mean per-channel change that makes a square count as "changed" and get re-analysed

# ---------------------------------------------------------------- tracking
RESYNC_SECONDS = 1.5
RESYNC_AFTER = int(RESYNC_SECONDS * 1000 / SCAN_MS)   # stable-but-unexplained scans before the tracker rebuilds from the screen
FAILSAFE_SECONDS = 4.0    # how long Fix / re-scan keeps retrying while the board can't be read as a legal position
MAX_UNDO = 3              # a tracked move that disappears from the screen (cancelled premove, takeback) is rolled back, up to this many plies
PREMOVE_HOLD_S = 90       # a premove shown on screen is waited for this long before the tracker assumes it is really out of sync
MAX_PLIES = 5             # how many missed moves the tracker will try to reconstruct
SEARCH_BUDGET = 0.2       # seconds the move-reconstruction search may take
RESYNC_ASSUME_CASTLING = True    # after a re-sync, assume castling is still allowed where king and rook stand on their home squares

# ---------------------------------------------------------------- engine
# Centipawn loss versus the engine's top line -> label
BEST_LOSS, GOOD_LOSS, INACCURATE_LOSS, MISTAKE_LOSS = 10, 40, 120, 300
MULTIPV = 4               # candidate moves analysed per position

# ---------------------------------------------------------------- human-like hints (Maia networks run by lc0)
MAIA_LEVELS = (1100, 1200, 1300, 1400, 1500, 1600, 1700, 1800, 1900)   # the published Maia nets
MAIA_NEEDED = (1100, 1200, 1300)      # nets for the 1000-1300 slider range (downloaded when the feature is switched on)
MAIA_TOPN = 5                         # how many of the most likely human moves are considered
MAIA_MIN_PROB = 0.05                  # ... and a move needs at least this probability to be shown (the likeliest always is)

COLORS = {"best": "#2f7bff", "good": "#2fbf4a", "inaccurate": "#f2c200",
          "mistake": "#ff8a00", "blunder": "#e0312d"}


def no_window():
    """subprocess/Popen keyword arguments that stop Windows opening a console window for each engine process
    (matters for the packaged, windowed .exe; harmless elsewhere)."""
    import sys
    return {"creationflags": 0x08000000} if sys.platform.startswith("win") else {}


def maia_level(elo):
    """Slider Elo -> nearest published Maia net (there is no 1000 net: the weakest is 1100)."""
    return min(MAIA_LEVELS, key=lambda l: abs(l - elo))


def search_limits(elo):
    """Elo (1000-1300) -> (max depth, max nodes). Stockfish's UCI_Elo floor is ~1320, so we
    weaken the *search* instead. These numbers are a heuristic: tweak them to taste."""
    t = (max(ELO_MIN, min(ELO_MAX, elo)) - ELO_MIN) / (ELO_MAX - ELO_MIN)
    return 2 + round(t * 3), int(1500 + t * 8500)


@dataclass
class Settings:
    elo: int = 1200
    engine_path: str = ""
    region: list = field(default_factory=list)    # [x, y, w, h] in logical screen px
    white_bottom: bool = True
    overlay: bool = True
    companion: bool = True
    only_my_turn: bool = True
    human_hints: bool = False     # Maia (via lc0): suggest the moves players of this rating tend to find
    lc0_path: str = ""
    maia_topn: int = 5            # how many likely human moves to consider
    maia_min_prob: float = 0.05   # ...and how likely a move must be to be shown
    scan_ms: int = 60             # screen scan interval
    learn: bool = True            # learn new piece looks while playing
    eval_bar: bool = True         # slim eval bar on the overlay and companion board
    companion_theme: str = "icy"  # "icy" (marble + glass pieces) or "classic"
    idle_throttle: bool = True    # scan less often while nothing on the board changes
    assume_castling: bool = True  # after a re-scan, assume castling is possible from the home squares
    hotkey_enabled: bool = True
    hotkey_swap: str = "Ctrl+Alt+S"       # swaps whose move it is
    update_repo: str = ""         # GitHub "owner/name" for "Check for updates"
    my_color: str = "auto"       # "white" / "black" (remembered from calibration) / "auto" = side at the bottom

    @classmethod
    def load(cls):
        try:
            data = json.loads(SETTINGS_FILE.read_text())
            return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        except Exception:
            return cls()

    def apply_to_config(self):
        """Copy the tunable settings onto the module constants the rest of the app reads."""
        g = globals()
        g["MAIA_TOPN"] = max(1, min(8, int(self.maia_topn)))
        g["MAIA_MIN_PROB"] = max(0.01, min(0.5, float(self.maia_min_prob)))
        g["SCAN_MS"] = max(30, min(250, int(self.scan_ms)))
        g["RESYNC_AFTER"] = int(g["RESYNC_SECONDS"] * 1000 / g["SCAN_MS"])
        g["LEARN_ENABLED"] = bool(self.learn)
        g["IDLE_THROTTLE"] = bool(self.idle_throttle)
        g["RESYNC_ASSUME_CASTLING"] = bool(self.assume_castling)

    def save(self):
        APP_DIR.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps(asdict(self), indent=2))
