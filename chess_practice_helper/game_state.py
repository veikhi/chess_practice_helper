"""Keeps a python-chess Board in sync with what the screen parser sees.

The parser gives an 8x8 grid of piece symbols (or None) in *screen* orientation. Each update the
tracker compares it with the tracked position and, if different, searches legal continuations
(1 ply, then 2 plies in case a frame was missed). This handles castling, en passant and
promotions for free, because the candidates are real legal moves. Fallbacks: board flip,
new game, and a full re-sync from the screen.
"""
import time

import chess

import config as C
from rules import plausible

START = chess.Board().piece_map()


def grid_to_map(grid, white_bottom):
    out = {}
    for r in range(8):
        for c in range(8):
            if grid[r][c]:
                f, rank = (c, 7 - r) if white_bottom else (7 - c, r)
                out[chess.square(f, rank)] = grid[r][c]
    return out


def cells_to_squares(cells, white_bottom):
    out = set()
    for r, c in cells:
        out.add(chess.square(*((c, 7 - r) if white_bottom else (7 - c, r))))
    return out


def mismatch(pm, det, ignore=()):
    bad = 0
    for sq in set(pm) | set(det):
        if sq in ignore:
            continue
        p = pm.get(sq)
        if (p.symbol() if p else None) != det.get(sq):
            bad += 1
    return bad


class Search:
    """One legal-move search, runnable anywhere: it only touches its own copy of the board."""
    def __init__(self, board, det, ign, tols):
        self.board, self.det, self.ign, self.tols = board, det, ign, tols

    def run(self):
        return find_moves(self.board, self.det, self.ign, self.tols)


def find_moves(board, det, ign, tols):
    """Find the shortest legal move sequence (<= MAX_PLIES) that explains the screen `det`, for each tolerance in
    `tols` in turn. Exact matches are preferred; every move must touch a square that differs (or was touched
    earlier), which keeps the search small. Works by pushing/popping on `board`, so give it a private copy."""
    pm0 = board.piece_map()
    diff = {sq for sq in set(pm0) | set(det) if sq not in ign
            and (pm0[sq].symbol() if sq in pm0 else None) != det.get(sq)}
    deadline = time.monotonic() + C.SEARCH_BUDGET
    for tol in tols:
        for depth in range(1, C.MAX_PLIES + 1):
            res = _dfs(board, det, ign, depth, diff, pm0, [], tol, deadline)
            if res:
                return res[1]
            if time.monotonic() > deadline:
                return None
    return None


def _dfs(b, det, ign, left, allowed, pm, seq, tol, deadline):
    best = None
    for m in list(b.legal_moves):
        if time.monotonic() > deadline:
            break
        if m.from_square not in allowed and m.to_square not in allowed:
            continue
        b.push(m)
        new = b.piece_map()
        mm = mismatch(new, det, ign)
        if left == 1:
            if mm <= tol and (best is None or mm < best[0]):
                best = (mm, seq + [m])
        elif mm <= 2 * (left - 1) + tol + 2:
            changed = {sq for sq in set(pm) | set(new) if pm.get(sq) != new.get(sq)}
            r = _dfs(b, det, ign, left - 1, allowed | changed, new, seq + [m], tol, deadline)
            if r and (best is None or r[0] < best[0]):
                best = r
        b.pop()
        if best and best[0] == 0:
            break
    return best


class GameTracker:
    TOL = 1      # squares allowed to disagree (misreads, overlay clutter)

    def __init__(self):
        self.white_bottom = True
        self.reset()

    def reset(self, white_bottom=None):
        if white_bottom is not None:
            self.white_bottom = bool(white_bottom)
        self.board = chess.Board()
        self.history = []
        self.fail = 0
        self._failed = None
        self._hidden = None                      # (picture, position) already checked for moves hidden under arrows
        self._premove = None                     # (picture, position, since): a move by the side NOT to move is on screen
        self.turn_certain = True                 # False after a re-sync that had to guess whose turn it is
        self.rights_known = True                 # False once castling rights are only *assumed* (after a re-sync)
        self.status = "Start position"

    def set_turn(self, white):
        """The user told us whose turn it is: from now on trust it."""
        self.board.turn, self.board.ep_square = bool(white), None
        self.turn_certain, self._premove = True, None

    def update(self, grid, ignore=frozenset(), unsure=()):
        """grid: 8x8 symbols. ignore: chess squares to skip (overlay arrows). unsure: grid cells that
        look occupied but match no piece (check glow, selection ring…) - treated as wildcards.
        Synchronous: runs every move search itself. See update_steps() for the version that lets a caller run
        the (up to SEARCH_BUDGET long) searches elsewhere."""
        steps = self.update_steps(grid, ignore, unsure)
        try:
            req = next(steps)
            while True:
                req = steps.send(req.run())
        except StopIteration as stop:
            return stop.value

    def update_steps(self, grid, ignore=frozenset(), unsure=()):
        """update() as a generator: whenever a move search is needed it *yields* a Search and expects the list of moves
        (or None) to be sent back. A driver on a worker thread can therefore run the search without holding any lock and
        drop the generator if the position changed meanwhile. The generator's return value is update()'s result."""
        use = len(unsure) <= C.MAX_UNSURE                        # many unknowns = real misread, don't hide it
        wild = lambda wb: cells_to_squares(unsure, wb) if use else set()
        sig = tuple(map(tuple, grid))
        ign = set(ignore) | wild(self.white_bottom)
        det = grid_to_map(grid, self.white_bottom)
        pm = self.board.piece_map()
        if mismatch(pm, det, ign) <= self.TOL:
            # Ignoring arrow-covered squares must not hide a real move (e.g. f2-f4 while an arrow lies over f2):
            # if that's the only reason the picture "matches", check once whether a legal move explains the
            # screen *exactly* - covered squares included. Garbled covered squares simply won't match.
            if ignore and mismatch(pm, det, wild(self.white_bottom)) > self.TOL and self._hidden != (sig, self.board.epd()):
                self._hidden = (sig, self.board.epd())
                moves = yield Search(self.board.copy(stack=False), det, wild(self.white_bottom), (0,))
                if moves:
                    return self._apply(moves)
            self.fail, self._failed, self._premove = 0, None, None
            return None
        epd = self.board.epd()
        if self._premove and self._premove[:2] == (sig, epd):      # the same premove picture as before
            if time.monotonic() - self._premove[2] < C.PREMOVE_HOLD_S:
                self.fail, self._failed = 0, None
                return None                                         # keep waiting; the status line says why
            self._premove, self.turn_certain = None, False          # shown for ages: it's really out of sync
        if sig == self._failed:                       # same unexplained picture again
            self.fail += 1
            self.status = f"Screen doesn't match – re-sync in {max(0, C.RESYNC_AFTER - self.fail)} scans"
            return self.sync_from_grid(grid, auto=True, unsure=unsure) if self.fail >= C.RESYNC_AFTER else None
        self._failed, self.fail = sig, 1
        flip = not self.white_bottom
        if mismatch(pm, grid_to_map(grid, flip), set(ignore) | wild(flip)) <= self.TOL:
            self.white_bottom = flip
            self.status = "Board flip detected"
            return {"type": "flip"}
        for wb in (True, False):
            if mismatch(START, grid_to_map(grid, wb), wild(wb)) <= 1:
                self.reset(wb)
                self.status = "New game detected"
                return {"type": "reset"}
        # Two explanations can fit the screen: moves played since (forward) or moves taken back (undo, e.g. a cancelled
        # premove). Pieces alone can't always tell them apart - a king walking back home looks like several plies undone -
        # so the shorter explanation wins and a tie goes to the forward move.
        k = self._undo_depth(det, ign)
        moves = yield Search(self.board.copy(stack=False), det, ign, (0,))
        if k and (not moves or k < len(moves)):
            return self._rollback(k)
        if not moves:
            moves = yield Search(self.board.copy(stack=False), det, ign, (self.TOL,))
        if not moves:                                  # the side NOT to move has moved: a premove, or a wrong turn?
            other = self.board.copy(stack=False)
            other.turn, other.ep_square = not self.board.turn, None
            moves = yield Search(other, det, ign, (0, self.TOL))
            if moves and self.turn_certain:            # a premove: don't commit it, wait for the opponent
                self._premove, self._failed, self.fail = (sig, epd, time.monotonic()), None, 0
                self.status = "Premove on screen – waiting for the opponent's move"
                return None
            if moves:
                self.board = other
                self.status = "Corrected side to move"
        if not moves:
            self.status = "Can't explain screen yet…"
            return None
        return self._apply(moves)

    def _undo_depth(self, det, ign):
        """How many of the last tracked plies (<= MAX_UNDO) must be taken back for the screen to match exactly; 0 if none."""
        n = min(C.MAX_UNDO, len(self.board.move_stack))
        if not n:
            return 0
        b = self.board.copy(stack=True)
        for k in range(1, n + 1):
            b.pop()
            if mismatch(b.piece_map(), det, ign) == 0:
                return k
        return 0

    def _rollback(self, k):
        for _ in range(k):
            self.board.pop()
        del self.history[-k:]
        self.fail, self._failed, self._premove, self._hidden = 0, None, None, None
        self.status = "Move cancelled on screen – took it back" if k == 1 else f"{k} moves taken back"
        return {"type": "undo", "k": k}

    def _apply(self, moves):
        for mv in moves:
            prev = self.board.copy(stack=False)
            self.history.append(self.board.san(mv))
            self.board.push(mv)
        self.fail, self._failed, self._premove, self.turn_certain = 0, None, None, True
        self.status = f"Tracked {self.history[-1]}"
        return {"type": "move", "prev": prev, "move": mv}

    def bad_squares(self, grid, ignore=frozenset(), unsure=()):
        """Squares where the screen disagrees with the tracked position (after wildcards)."""
        ign = set(ignore) | (cells_to_squares(unsure, self.white_bottom) if len(unsure) <= C.MAX_UNSURE else set())
        det, pm = grid_to_map(grid, self.white_bottom), self.board.piece_map()
        return {sq for sq in set(pm) | set(det) if sq not in ign
                and (pm[sq].symbol() if sq in pm else None) != det.get(sq)}

    def certain_cells(self, grid, prev_grid, ignore=frozenset(), unsure=()):
        """{(row, col): symbol} the tracker is sure about, for the recogniser to learn from; empty unless the screen
        and the tracked position agree everywhere (apart from unreadable squares). An unreadable square only counts
        if it held the same piece in the previous picture - i.e. the piece stood still and something was drawn on it."""
        if (self.fail or self._premove or len(unsure) > C.MAX_UNSURE
                or self.bad_squares(grid, ignore, unsure)):
            return {}
        skip = set(ignore)
        out = {}
        for r in range(8):
            for c in range(8):
                sq = chess.square(*((c, 7 - r) if self.white_bottom else (7 - c, r)))
                p = self.board.piece_at(sq)
                if not p or sq in skip:
                    continue
                if grid[r][c] == p.symbol() or ((r, c) in unsure and prev_grid and prev_grid[r][c] == p.symbol()):
                    out[(r, c)] = p.symbol()
        return out

    def hard_resync(self, grid, turn=None, unsure=(), prefer=None):
        """Fail-safe: throw the tracked game away and rebuild purely from a fresh scan.
        The start position gives a proper new game (castling rights known); anything else is rebuilt
        from the pieces on screen (castling/en-passant rights unknown). `prefer` is the side to assume to move
        when nothing on screen says. On failure the old state is kept and the status says exactly why."""
        wild = cells_to_squares(unsure, self.white_bottom) if len(unsure) <= C.MAX_UNSURE else set()
        if mismatch(START, grid_to_map(grid, self.white_bottom), wild) == 0:
            self.reset(self.white_bottom)
            self.status = "Start position found – new game"
            return {"type": "reset"}
        old_history = self.history
        self.history = []
        ev = None
        for fill in ((True, False) if unsure else (True,)):     # unreadable squares: keep what we tracked, else leave empty
            ev = self.sync_from_grid(grid, turn, unsure=unsure, prefer=prefer, fill_unsure=fill)
            if ev:
                break
        if not ev:
            self.history = old_history                 # keep the old game; status already says why
            return None
        self._hidden, self._premove, self._failed, self.fail = None, None, None, 0
        side = "White" if self.board.turn else "Black"
        castle = " · castling inferred from piece positions" if C.RESYNC_ASSUME_CASTLING else " · castling rights unknown"
        self.status = f"Restarted from the screen – {side} to move{castle} (wrong side? press ⇄)"
        return ev

    def sync_from_grid(self, grid, turn=None, auto=False, unsure=(), prefer=None, fill_unsure=True):
        """Rebuild the position from the screen. Castling/en-passant rights are unknown -> none.
        Squares the parser couldn't identify keep whatever piece we already tracked there (fill_unsure)."""
        det = grid_to_map(grid, self.white_bottom)
        known = self.board.piece_map()
        if fill_unsure and len(unsure) <= C.MAX_UNSURE:
            for sq in cells_to_squares(unsure, self.white_bottom):
                if sq not in det and sq in known:
                    det[sq] = known[sq].symbol()
        if turn is not None:
            order = [turn]
        else:                                          # pieces that just arrived tell us who moved last
            new = [v for sq, v in det.items() if sq not in known or known[sq].symbol() != v]
            movers = {v.isupper() for v in new}
            lead = [not movers.pop()] if len(movers) == 1 else ([prefer] if prefer is not None else [])
            order = list(dict.fromkeys(lead + [self.board.turn, not self.board.turn]))
        for t in order:
            b = chess.Board(None)
            b.set_piece_map({sq: chess.Piece.from_symbol(s) for sq, s in det.items()})
            b.turn = t
            assumed = False
            if C.RESYNC_ASSUME_CASTLING:               # the screen can't show castling rights; infer what is possible
                b.castling_rights = chess.BB_CORNERS
                inferred = b.clean_castling_rights()   # only where a king and rook still stand on their home squares
                if self.rights_known:                  # a game we really tracked: rights that were lost never come back
                    inferred &= self.board.castling_rights
                b.castling_rights, assumed = inferred, True
            if plausible(b):
                self.board, self.fail, self._failed, self._premove = b, 0, None, None
                self.turn_certain = turn is not None
                self.rights_known = False
                self.history.append("⟲")
                self.status = (("Auto re-synced" if auto else "Synced") + " from screen"
                               + (" (castling inferred from piece positions)" if assumed else " (castling rights unknown)"))
                return {"type": "resync"}
        wk, bk = list(det.values()).count("K"), list(det.values()).count("k")
        why = (f"I see {wk} white and {bk} black kings (need 1 each)" if (wk, bk) != (1, 1)
               else "more queens/rooks/bishops/knights than promotions allow, too many pawns, or a side in an impossible check")
        names = sorted(chess.square_name(s) for s in cells_to_squares(unsure, self.white_bottom))
        if names:
            why += f"; can't read {', '.join(names[:6])}"
        self.status = f"Can't read the position: {why}. Move the mouse off the board, close any pop-ups/arrows and try again."
        self.fail = 0                                  # retry after another RESYNC_AFTER scans
        return None
