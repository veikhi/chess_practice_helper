"""UCI engine wrapper: strength-limited MultiPV analysis, candidate labels and move rating.

All engine work happens on one background thread; the UI only calls request()/poll().
"""
import queue
import threading
from dataclasses import dataclass

import chess
import chess.engine

import config as C
from human_model import HumanModel
from rules import plausible


def classify(loss, is_top=False):
    if is_top or loss <= C.BEST_LOSS:
        return "best"
    if loss <= C.GOOD_LOSS:
        return "good"
    if loss <= C.INACCURATE_LOSS:
        return "inaccurate"
    return "mistake" if loss <= C.MISTAKE_LOSS else "blunder"


@dataclass
class Candidate:
    move: chess.Move
    cp: int            # score from the mover's point of view
    label: str
    prob: float = None  # Maia: how likely a player of this rating is to choose it (None = Stockfish-only hints)


@dataclass
class Analysis:
    key: str           # board.epd() of the analysed position
    turn: bool
    candidates: list   # best/good/inaccurate moves only
    eval_white: int    # centipawns, White's point of view
    only_move: bool = False   # the best move beats the runner-up by ONLY_MOVE_CP or more


@dataclass
class Rating:
    move: chess.Move
    san: str
    label: str
    loss: int
    mover: bool
    prob: float = None  # Maia: how often players of this rating choose this move (None = not available)


class EngineManager:
    def __init__(self):
        self._out = queue.Queue()
        self._job = None
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = False
        self._elo = 1200
        self._dirty = True
        self._cache = {}
        self._mcache = {}                       # (position, move) -> cp for moves outside the MultiPV lines
        self.engine = None
        self._path = None
        self._reset = False                     # fail-safe asked for a clean slate
        self._human_cfg = None                  # (lc0 path, Maia weights dir) while human-like hints are switched on
        self._human = None                      # HumanModel, created and used on the worker thread only

    # ---- public API (UI thread) ----
    def start(self, path):
        self._path = path
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self):
        self._stop = True
        self._wake.set()

    def set_elo(self, elo):
        self._elo, self._dirty = elo, True

    def reset(self):
        """Clean slate (fail-safe): drop the queued job, restart Stockfish (and Maia) and forget every cached result.
        Call request() afterwards for the position to analyse."""
        with self._lock:
            self._job = None
            self._reset = True
            self._wake.set()

    def enable_human(self, lc0_path, weights_dir):
        """Switch on human-like (Maia) hints. Failures fall back to plain Stockfish hints by themselves."""
        with self._lock:
            self._human_cfg = (str(lc0_path), str(weights_dir))

    def disable_human(self):
        with self._lock:
            self._human_cfg = None

    def request(self, board, prev=None, move=None):
        """Analyse `board`; if prev/move are given, also rate that move played from `prev`."""
        with self._lock:
            self._job = (board, prev, move)
            self._wake.set()

    def poll(self):
        items = []
        while True:
            try:
                items.append(self._out.get_nowait())
            except queue.Empty:
                return items

    # ---- worker thread ----
    def _launch(self):
        """(Re)start the engine process; strength options are re-applied before the next search."""
        self.engine = chess.engine.SimpleEngine.popen_uci(self._path, **C.no_window())
        opts = self.engine.options
        self.engine.configure({k: v for k, v in {"Threads": 1, "Hash": 32}.items() if k in opts})
        self._dirty = True
        self._cache.clear()
        self._mcache.clear()

    def _loop(self):
        try:
            self._launch()
            self._out.put(("status", "Engine ready: " + self.engine.id.get("name", "UCI engine")))
        except Exception as e:
            self._out.put(("error", f"Engine failed to start: {e}"))
            return
        while not self._stop:
            self._wake.wait(0.5)
            with self._lock:
                job, self._job = self._job, None
                reset, self._reset = self._reset, False
                self._wake.clear()
            if reset:
                self._fresh_start()
            if job:
                self._run(job)
        try:
            self.engine.quit()
        except Exception:
            pass
        if self._human:
            self._human.close()

    def _fresh_start(self):
        """Restart the engine processes so nothing from the old game (hash, caches, a wedged process) survives."""
        if self._human:                                    # re-created on demand by _ensure_human
            self._human.close()
            self._human = None
        try:
            self.engine.close()
        except Exception:
            pass
        try:
            self._launch()
            self._out.put(("status", "Engine restarted"))
        except Exception as err:
            self._out.put(("error", f"Engine could not be restarted: {err!r} – restart the app."))

    # ---- human-like hints (Maia) ----
    def _drop_human(self, why):
        """Give up on Maia for this session (the Stockfish hints carry on) and tell the UI."""
        if self._human:
            self._human.close()
        self._human = None
        with self._lock:
            self._human_cfg = None
        self._out.put(("error", f"Human-like hints switched off: {why}"))
        self._out.put(("human_off", None))

    def _ensure_human(self):
        """The running HumanModel set to the net for the current Elo, or None if the feature is off/unusable."""
        with self._lock:
            cfg = self._human_cfg
        if not cfg:
            if self._human:
                self._human.close()
                self._human = None
            return None
        try:
            if self._human is not None and self._human.lc0 != cfg[0]:
                self._human.close()
                self._human = None
            if self._human is None:
                self._human = HumanModel(*cfg)
                self._human.start()
                self._out.put(("status", f"Human-like hints on ({self._human.name}, Maia networks)"))
            self._human.set_level(C.maia_level(self._elo))
            return self._human
        except Exception as err:
            self._drop_human(f"{err}")
            return None

    def _human_candidates(self, board, lines, human):
        """The moves a player of this rating is most likely to find, graded by Stockfish; sound ones only."""
        try:
            policy = human.policy(board)
        except Exception as err:
            self._drop_human(f"lc0 stopped answering ({err})")
            return None
        best_move, best = lines[0]
        cands = []
        for i, (m, p) in enumerate(policy[:C.MAIA_TOPN]):
            if i and p < C.MAIA_MIN_PROB:
                break
            cp = self._score(board, m)
            label = classify(best - cp, is_top=(m == best_move))
            if label in ("best", "good", "inaccurate"):
                cands.append(Candidate(m, cp, label, p))
        return cands

    def _skip(self, board, why):
        """Tell the UI this position has no hints (so it isn't left waiting) and why."""
        self._out.put(("error", why))
        self._out.put(("analysis", Analysis(board.epd(), board.turn, [], 0)))

    def _run(self, job):
        """Run one job. If the engine process dies, restart it and retry once; a position that kills it
        twice is skipped (and its FEN reported) instead of taking the whole session down."""
        board = job[0]
        if not plausible(board):                       # Stockfish exits on impossible positions (e.g. 3 queens + 8 pawns)
            return self._skip(board, "That position isn't a legal chess position (misread piece?) – hints paused. "
                                     "Try the Fail-safe button again once the board is still.")
        if job[1] is not None and not plausible(job[1]):
            job = (board, None, None)                  # can't rate a move from a position the engine can't load
        for attempt in (1, 2):
            try:
                return self._handle(*job)
            except chess.engine.EngineTerminatedError as err:
                why = str(err) or "engine terminated"
                try:
                    self.engine.close()
                except Exception:
                    pass
                if attempt == 2:
                    try:                                # leave a live engine behind for the next position
                        self._launch()
                    except Exception:
                        pass
                    return self._skip(board, f"Engine crashed twice on this position – skipped ({why}). "
                                             f"FEN: {board.fen()}")
                self._out.put(("status", f"Engine process died ({why}) – restarting it. "
                                         f"Position: {board.fen()}"))
                try:
                    self._launch()
                except Exception as err2:
                    return self._skip(board, f"Engine restart failed: {err2}")
            except Exception as e:
                return self._out.put(("error", f"Engine error: {e!r}"))

    def _apply_strength(self):
        """Set the UCI strength options we can, then rely on depth/node limits for the rest.

        Stockfish's UCI_Elo floor is ~1320 and Skill Level only influences its own `bestmove`,
        not the MultiPV lines we read, so the depth/node limit (config.search_limits) is what
        really keeps suggestions and evaluations at roughly 1000-1300 strength."""
        o, cfg = self.engine.options, {}
        if "UCI_LimitStrength" in o and "UCI_Elo" in o:
            cfg["UCI_LimitStrength"] = True
            cfg["UCI_Elo"] = max(o["UCI_Elo"].min or 1320, min(o["UCI_Elo"].max or 3190, self._elo))
        if "Skill Level" in o:
            cfg["Skill Level"] = round((self._elo - C.ELO_MIN) / (C.ELO_MAX - C.ELO_MIN) * 3)
        if cfg:
            self.engine.configure(cfg)
        self._cache.clear()
        self._mcache.clear()

    def _limit(self):
        depth, nodes = C.search_limits(self._elo)
        return chess.engine.Limit(depth=depth, nodes=nodes)

    def _lines(self, board):
        """[(move, cp_for_side_to_move)] best first, cached per position."""
        key = board.epd()
        if key not in self._cache:
            infos = self.engine.analyse(board, self._limit(), multipv=C.MULTIPV)
            lines = [(i["pv"][0], i["score"].pov(board.turn).score(mate_score=10000))
                     for i in infos if i.get("pv") and "score" in i]
            lines.sort(key=lambda t: -t[1])
            if len(self._cache) > 32:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = lines
        return self._cache[key]

    def _score(self, board, move):
        """Centipawns (side to move's view) after `move`: from the MultiPV lines, else a search restricted to it."""
        cp = next((s for m, s in self._lines(board) if m == move), None)
        if cp is None:
            k = (board.epd(), move.uci())
            if k not in self._mcache:
                info = self.engine.analyse(board, self._limit(), root_moves=[move])
                if len(self._mcache) > 128:
                    self._mcache.pop(next(iter(self._mcache)))
                self._mcache[k] = info["score"].pov(board.turn).score(mate_score=10000)
            cp = self._mcache[k]
        return cp

    def _handle(self, board, prev, move):
        if self._dirty:
            self._apply_strength()
            self._dirty = False
        key = board.epd()
        human = self._ensure_human()
        if board.is_game_over():
            self._out.put(("analysis", Analysis(key, board.turn, [], 0)))
        else:
            lines = self._lines(board)
            top = lines[0][1]
            cands = self._human_candidates(board, lines, human) if human else None
            if not cands:                          # Maia off, unavailable, or all its likely moves are mistakes
                cands = []
                for i, (m, cp) in enumerate(lines):
                    label = classify(top - cp, is_top=(i == 0))
                    if label in ("best", "good", "inaccurate"):
                        cands.append(Candidate(m, cp, label))
            only = len(lines) > 1 and top - lines[1][1] >= C.ONLY_MOVE_CP
            self._out.put(("analysis", Analysis(key, board.turn, cands, top if board.turn else -top, only)))
        if prev is not None and move is not None:
            self._out.put(("rating", self._rate(prev, move)))

    def _rate(self, prev, move):
        lines = self._lines(prev)
        best = lines[0][1]
        loss = max(0, best - self._score(prev, move))
        prob = None
        if self._human is not None:
            try:
                prob = next((p for m, p in self._human.policy(prev) if m == move), 0.0)
            except Exception as err:
                self._drop_human(f"lc0 stopped answering ({err})")
        return Rating(move, prev.san(move), classify(loss, lines[0][0] == move), loss, prev.turn, prob)
