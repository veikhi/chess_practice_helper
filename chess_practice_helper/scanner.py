"""Background board scanning.

The UI thread only grabs the screen (Qt wants that on the GUI thread) and shows results. Recognising the picture,
updating the game tracker - including the move search that can take up to SEARCH_BUDGET - and learning new piece
looks all happen here, so a slow scan can never freeze the window.

Thread rules: `owner.lock` (an RLock) protects the recogniser, the tracker and the scan fields; this thread holds it
only for the quick parts and *releases it while a move search runs* (searches work on a private copy of the board). If
anything changed while it searched (`owner.epoch` bumped, position or orientation different), the scan is dropped.
"""
import threading
import time

import numpy as np

import config as C


class Scanner(threading.Thread):
    def __init__(self, owner):
        super().__init__(daemon=True, name="board-scanner")
        self.h = owner
        self._cv, self._img, self._quit = threading.Condition(), None, False
        self.sig, self.stable = None, 0
        self._prev, self._last_change = None, time.monotonic()      # idle detection (see submit)
        self.last_known = [[None] * 8 for _ in range(8)]     # last successfully read symbol per square
        self._learn_sig, self._last_save, self.dirty = None, 0.0, False

    # ---- called from the UI thread
    def submit(self, img):
        """Hand over the newest picture (an older one not yet processed is dropped). Returns the scan interval (ms) the
        caller should use next: SCAN_MS while the board is changing, IDLE_MS once it has sat unchanged for IDLE_AFTER_S.
        Any change snaps back to SCAN_MS; so does anything the tracker is still sorting out (a premove on screen, an
        unexplained position), so a re-sync doesn't take longer than it should."""
        now = time.monotonic()
        prev, self._prev = self._prev, img
        if prev is None or prev.shape != img.shape or (not np.array_equal(prev, img) and
                                                        np.abs(prev.astype(np.int16) - img).mean() > C.IDLE_DIFF):
            self._last_change = now
        with self._cv:
            self._img = img
            self._cv.notify()
        t = self.h.tracker
        busy = bool(t.fail or t._premove)
        idle = C.IDLE_THROTTLE and not busy and now - self._last_change >= C.IDLE_AFTER_S
        return C.IDLE_MS if idle else C.SCAN_MS

    def reset(self):
        with self.h.lock:
            self.sig, self.stable = None, 0

    def stop(self):
        with self._cv:
            self._quit = True
            self._cv.notify()
        self.join(2)

    # ---- the thread
    def run(self):
        while True:
            with self._cv:
                while self._img is None and not self._quit:
                    self._cv.wait(0.5)
                if self._quit:
                    return
                img, self._img = self._img, None
            try:
                self.process(img)
            except Exception as e:                           # never let the scan loop die
                self.h.bridge.log.emit(f"Scan error: {e!r}")

    @staticmethod
    def _advance(steps, value):
        """Run the tracker's generator to its next search. -> (event, None) when finished, else (None, Search)."""
        try:
            return None, steps.send(value)
        except StopIteration as done:
            return done.value, None

    def process(self, img):
        h, t0 = self.h, time.perf_counter()
        with h.lock:
            if not h.rec.ready or len(h.s.region) != 4:
                return
            epoch = h.epoch
            grid = h.rec.recognize(img)
            unsure = set(h.rec.last_unsure)
            h.grid, h.unsure = grid, unsure
            sig = tuple(map(tuple, grid))
            self.stable = self.stable + 1 if sig == self.sig else 1
            self.sig = sig
            for r in range(8):
                for c in range(8):
                    if (r, c) not in unsure:
                        self.last_known[r][c] = grid[r][c]
            if self.stable < C.STABLE_SCANS:                 # still animating / not yet stable: look again next time
                return
            covered = h.covered
            steps = h.tracker.update_steps(grid, covered, unsure)
            token = (h.tracker.board.epd(), h.tracker.white_bottom)
            ev, req = self._advance(steps, None)
        while req is not None:
            moves = req.run()                                # the slow part: no lock held
            with h.lock:
                if h.epoch != epoch or (h.tracker.board.epd(), h.tracker.white_bottom) != token:
                    steps.close()                            # the user changed things meanwhile: forget this scan
                    return
                ev, req = self._advance(steps, moves)
        with h.lock:
            if h.epoch != epoch:
                return
            learned = self._maybe_learn(img, grid, covered, unsure, ev) if C.LEARN_ENABLED else 0
            t = h.tracker
            rep = dict(epoch=epoch, ev=ev, status=t.status, fail=t.fail, key=t.board.epd(), bad=None, learned=learned,
                       ms=time.perf_counter() - t0)
            if not ev and t.fail >= 2 and h.markers and h.s.overlay and h._suppress != rep["key"]:
                rep["bad"] = t.bad_squares(grid, covered, unsure)
        h.bridge.scanned.emit(rep)

    def _maybe_learn(self, img, grid, covered, unsure, ev):
        """Teach the recogniser new looks of pieces the tracker is certain about (see PieceRecognizer.learn)."""
        h = self.h
        truth = h.tracker.certain_cells(grid, self.last_known, covered, unsure)
        if not truth:
            return 0
        added = 0
        glowing = {rc for rc in truth if rc in unsure}
        if glowing and self._learn_sig != self.sig:          # unreadable-but-certain squares: once per picture
            self._learn_sig = self.sig
            added += h.rec.learn(img, truth, only=glowing)
        if ev and ev.get("type") == "move":                  # roughly-read squares: once per tracked move
            added += h.rec.learn(img, truth)
        if added:
            self.dirty = True
        if self.dirty and time.monotonic() - self._last_save > 20:
            self.save_now()
        return added

    def save_now(self):
        with self.h.lock:
            if self.h.rec.ready:
                self.h.rec.save(C.TEMPLATE_FILE)
            self.dirty, self._last_save = False, time.monotonic()
