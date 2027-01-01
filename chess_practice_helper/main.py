"""Chess Practice Helper – control panel and main loop.  Run:  python main.py"""
import functools
import sys
import threading
import time
from pathlib import Path

import chess
from PySide6.QtCore import QObject, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QGroupBox, QHBoxLayout, QLabel,
                               QPushButton, QToolButton, QSlider, QSpinBox, QVBoxLayout, QWidget)

import board_parser as B
import evalfmt
import config as C
from engine_downloader import ensure_engine
from engine_manager import EngineManager
from human_downloader import ensure_human
from hotkeys import HotkeyManager
from scanner import Scanner
from settings_dialog import SettingsDialog
from game_state import GameTracker
from overlay import TRIM, CompanionBoard, OverlayWindow, RegionSelector, covered_squares

LEGEND = ("<span style='color:%(best)s'>■ Best</span> &nbsp; <span style='color:%(good)s'>■ Good</span> &nbsp; "
          "<span style='color:%(inaccurate)s'>■ Inaccurate</span> &nbsp; <span style='color:%(mistake)s'>■ Mistake</span>"
          " &nbsp; <span style='color:%(blunder)s'>■ Blunder</span>" % C.COLORS)


def fmt_eval(cp):
    return "mate" if abs(cp) >= 9000 else f"{cp / 100:+.2f}"


class Bridge(QObject):
    log = Signal(str)
    engine_ready = Signal(str)
    scanned = Signal(object)            # one finished scan from the background scanner
    human_ready = Signal(str, str)      # lc0 path, Maia weights folder
    human_off = Signal()


def locked(fn):
    """Run a Helper method while holding the scanner lock (tracker/recogniser are shared with the scan thread)."""
    @functools.wraps(fn)
    def wrapper(self, *a, **k):
        with self.lock:
            return fn(self, *a, **k)
    return wrapper


class Helper(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Chess Practice Helper")
        self.s = C.Settings.load()
        self.s.apply_to_config()
        self.tracker = GameTracker()
        self.tracker.white_bottom = self.s.white_bottom
        self.rec = B.PieceRecognizer()
        if C.TEMPLATE_FILE.exists():
            self.rec.load(C.TEMPLATE_FILE)
        self.engine = EngineManager()
        self.engine.set_elo(self.s.elo)
        self.overlay, self.companion = OverlayWindow(), CompanionBoard()
        self.overlay.set_show_bar(self.s.eval_bar)
        self.companion.set_theme(self.s.companion_theme)
        self.companion.set_show_bar(self.s.eval_bar)
        self.analysis = self.rating = self.grid = None
        self.markers, self.covered = [], frozenset()
        self.lock = threading.RLock()      # guards tracker + recogniser + scan fields, shared with the scan thread
        self.epoch = 0                     # bumped by every user action that rewrites the game state: stale scans are dropped
        self.unsure, self._suppress, self._scan_ms = set(), None, None
        self._busy = False        # True while a hard rescan (fail-safe / calibrate capture) owns the screen
        self._calibrate_next = False   # 'Set up board' is waiting for the region before it calibrates
        self.bridge = Bridge()
        self.bridge.log.connect(self.log)
        self.bridge.engine_ready.connect(self.on_engine_ready)
        self.bridge.human_ready.connect(self.on_human_ready)
        self.bridge.human_off.connect(self.on_human_off)
        self.opt_boxes = {}
        self.hotkeys = HotkeyManager(self)
        self.hotkeys.triggered.connect(self.swap_turn)
        self._build_ui()
        self.apply_hotkey()
        self.apply_region()
        self.companion.setVisible(self.s.companion)
        self.bridge.scanned.connect(self.on_scanned)
        self.scanner = Scanner(self)
        self.scanner.start()
        self.scan_timer = QTimer(self, interval=C.SCAN_MS, timeout=self.tick)
        self.scan_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.scan_timer.start()
        self.poll_timer = QTimer(self, interval=100, timeout=self.poll)
        self.poll_timer.start()
        self.elo_timer = QTimer(self, singleShot=True, interval=300, timeout=self.request)
        QTimer.singleShot(200, self.setup_engine)
        self.refresh()

    # ------------------------------------------------------------ UI
    def _btn(self, text, fn):
        b = QPushButton(text)
        b.clicked.connect(lambda _=False: fn())
        return b

    def _build_ui(self):
        L = QVBoxLayout(self)
        L.setSpacing(8)
        self.setMinimumWidth(430)

        # -- what is going on right now
        row = QHBoxLayout()
        self.head_lbl = QLabel()
        self.head_lbl.setStyleSheet("font-size: 18px; font-weight: 600;")
        row.addWidget(self.head_lbl, 1)
        swap = QToolButton()
        swap.setText("⇄")
        swap.setToolTip("Wrong side to move? Click to swap.")
        swap.clicked.connect(lambda _=False: self.swap_turn())
        row.addWidget(swap)
        gear = QToolButton()
        gear.setText("⚙")
        gear.setToolTip("Settings")
        gear.clicked.connect(lambda _=False: self.open_settings())
        row.addWidget(gear)
        L.addLayout(row)
        self.eval_lbl, self.rating_lbl = QLabel(), QLabel()

        # -- the three things you actually do
        row = QHBoxLayout()
        self.setup_btn = self._btn("Set up board", self.setup_board)
        self.setup_btn.setToolTip("Finds the board on screen and learns your piece set. Do this once, with a game at "
                                  "the starting position showing.")
        fix = self._btn("⚠ Fix / re-scan", self.failsafe)
        fix.setToolTip("Something looks wrong? Rescans the board, forgets everything and restarts the hints from the "
                       "position on screen.")
        fix.setStyleSheet("QPushButton { font-weight: bold; }")
        for b in (self.setup_btn, fix, self._btn("New game", self.reset_game)):
            b.setMinimumHeight(34)
            row.addWidget(b)
        L.addLayout(row)
        self.region_lbl = QLabel()
        self.region_lbl.setWordWrap(True)
        self.region_lbl.setStyleSheet("color: gray;")
        L.addWidget(self.region_lbl)

        # -- level + human-like hints
        row = QHBoxLayout()
        row.addWidget(QLabel("Level"))
        self.elo_slider = QSlider(Qt.Orientation.Horizontal)
        self.elo_spin = QSpinBox()
        for w in (self.elo_slider, self.elo_spin):
            w.setRange(C.ELO_MIN, C.ELO_MAX)
            w.setSingleStep(25)
            w.setValue(self.s.elo)
        self.elo_slider.setPageStep(50)
        self.elo_slider.valueChanged.connect(self.elo_spin.setValue)
        self.elo_spin.valueChanged.connect(self.elo_slider.setValue)
        self.elo_spin.valueChanged.connect(self.on_elo)
        row.addWidget(self.elo_slider, 1)
        row.addWidget(self.elo_spin)
        L.addLayout(row)
        self.elo_lbl = QLabel()
        self.elo_lbl.setWordWrap(True)
        self.elo_lbl.setStyleSheet("color: gray;")
        L.addWidget(self.elo_lbl)
        self.human_box = QCheckBox("Human-like hints: the moves players of this level usually find")
        self.human_box.setToolTip("Uses the Maia networks (trained on real games at each rating) through lc0. Stockfish "
                                  "still colours the moves by quality and only sound moves are shown. Downloads ~4 MB of "
                                  "networks; on Windows also lc0 (~22 MB). On macOS/Linux lc0 must be installed already.")
        self.human_box.setChecked(self.s.human_hints)
        self.human_box.toggled.connect(self.on_human_toggle)
        L.addWidget(self.human_box)
        self.human_lbl = QLabel()
        self.human_lbl.setWordWrap(True)
        self.human_lbl.setStyleSheet("color: gray;")
        L.addWidget(self.human_lbl)
        self.on_elo(self.s.elo, request=False)

        # -- everything else, out of the way
        self.more_btn = QToolButton()
        self.more_btn.setText("More options")
        self.more_btn.setCheckable(True)
        self.more_btn.setArrowType(Qt.ArrowType.RightArrow)
        self.more_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.more_btn.setAutoRaise(True)
        L.addWidget(self.more_btn)
        self.more = QWidget()
        v = QVBoxLayout(self.more)
        v.setContentsMargins(12, 0, 0, 0)
        row = QHBoxLayout()
        for t, f in (("Auto-detect board", self.auto_detect), ("Select region…", self.select_region),
                     ("Calibrate", self.calibrate), ("Sync from screen", self.sync)):
            row.addWidget(self._btn(t, f))
        v.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("I play:"))
        self.side_box = QComboBox()
        self.side_box.addItems(["Auto (side at the bottom)", "White", "Black"])
        self.side_box.setToolTip("Auto follows the side at the bottom of the board, which is right for almost everyone. "
                                 "White/Black tell the app which way up the board is on screen.")
        self.side_box.currentIndexChanged.connect(self.on_side)
        row.addWidget(self.side_box)
        row.addStretch()
        v.addLayout(row)
        self._set_side_box()
        for text, attr, fn in (("Show hints on the board", "overlay", self.on_overlay_toggle),
                               ("Show the companion board window", "companion", self.on_companion_toggle),
                               ("Only show hints on my turn", "only_my_turn", self.on_option)):
            cb = QCheckBox(text)
            cb.setChecked(getattr(self.s, attr))
            cb.toggled.connect(lambda val, a=attr, f=fn: (setattr(self.s, a, val), f()))
            self.opt_boxes[attr] = cb
            v.addWidget(cb)
        legend = QLabel(LEGEND)
        v.addWidget(legend)
        self.more.setVisible(False)
        L.addWidget(self.more)

        def toggle_more(on):
            self.more.setVisible(on)
            self.more_btn.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)
            self.adjustSize()
        self.more_btn.toggled.connect(toggle_more)

        # -- status
        L.addWidget(self.eval_lbl)
        L.addWidget(self.rating_lbl)
        self.moves_lbl, self.status_lbl, self.log_lbl = QLabel(), QLabel(), QLabel()
        self.status_lbl.setStyleSheet("color: gray;")
        self.log_lbl.setStyleSheet("color: gray;")
        for lbl in (self.eval_lbl, self.rating_lbl, self.moves_lbl, self.status_lbl, self.log_lbl):
            lbl.setWordWrap(True)
            lbl.setTextFormat(Qt.TextFormat.RichText)
        L.addWidget(self.moves_lbl)
        L.addWidget(self.status_lbl)
        L.addWidget(self.log_lbl)
        self.log("Starting…")

    def log(self, msg):
        self.log_lbl.setText(f"<i>{msg}</i>")

    # ------------------------------------------------------------ engine
    def setup_engine(self):
        def work():
            try:
                path = ensure_engine(self.s.engine_path, progress=self.bridge.log.emit)
                self.bridge.engine_ready.emit(path)
            except Exception as e:
                self.bridge.log.emit(f"Engine setup failed: {e}")
        threading.Thread(target=work, daemon=True).start()

    def on_engine_ready(self, path):
        self.s.engine_path = path
        self.s.save()
        self.engine.start(path)
        if self.s.human_hints:
            self.setup_human()
        self.request()

    def on_elo(self, v, request=True):
        self.s.elo = v
        if self.s.human_hints:
            self.elo_lbl.setText(f"Hints come from the Maia-{C.maia_level(v)} network (players around {C.maia_level(v)}).")
        else:
            d, _ = C.search_limits(v)
            self.elo_lbl.setText(f"Stockfish limited to a shallow search (depth {d}) to play around this level.")
        self.engine.set_elo(v)
        if request:
            self.elo_timer.start()

    # ------------------------------------------------------------ human-like hints (Maia)
    def on_human_toggle(self, on):
        self.s.human_hints = on
        self.s.save()
        self.on_elo(self.s.elo, request=False)
        if on:
            self.setup_human()
        else:
            self.engine.disable_human()
            self.human_lbl.setText("")
            self.analysis = None
            self.request()

    def setup_human(self):
        """Find/download lc0 + the Maia networks off the UI thread, then hand them to the engine worker."""
        self.human_lbl.setText("<i>Setting up Maia…</i>")
        def work():
            try:
                lc0, wdir = ensure_human(self.s.lc0_path, progress=self.bridge.log.emit)
                self.bridge.human_ready.emit(lc0, wdir)
            except Exception as e:
                self.bridge.log.emit(f"Human-like hints unavailable: {e}")
                self.bridge.human_off.emit()
        threading.Thread(target=work, daemon=True).start()

    def on_human_ready(self, lc0, wdir):
        if not self.s.human_hints:
            return
        self.s.lc0_path = lc0
        self.s.save()
        self.engine.enable_human(lc0, wdir)
        self.human_lbl.setText("<i>Maia on – hints are the moves players of this rating usually find.</i>")
        self.analysis = None
        self.request()

    def on_human_off(self):
        """Setup failed or the engine layer gave up on lc0: untick, Stockfish hints carry on."""
        self.s.human_hints = False
        self.s.save()
        self.human_box.blockSignals(True)
        self.human_box.setChecked(False)
        self.human_box.blockSignals(False)
        self.human_lbl.setText("<i>Maia is off (see the log line below); using Stockfish hints.</i>")
        self.on_elo(self.s.elo, request=False)

    @locked
    def request(self, prev=None, move=None):
        self.engine.request(self.tracker.board.copy(stack=False), prev, move)

    @locked
    def poll(self):
        items = self.engine.poll()
        for kind, p in items:
            if kind == "analysis" and p.key == self.tracker.board.epd():
                self.analysis = p
            elif kind == "rating":
                self.rating = p
            elif kind == "human_off":
                self.on_human_off()
            else:
                self.log(p)
        if items:
            self.refresh()

    # ------------------------------------------------------------ board / region
    def apply_region(self):
        r = self.s.region
        if len(r) == 4:
            self.overlay.place(*r)
            self.overlay.setVisible(self.s.overlay)
            self.region_lbl.setText("Board ready ✓" if self.rec.ready else
                                    "Board found – put the pieces on their starting squares and click Set up board again.")
        else:
            self.region_lbl.setText("First time? Open a game at the starting position and click Set up board.")

    def set_region(self, x, y, w, h):
        self.s.region = [x, y, w, h]
        self.s.save()
        self.apply_region()
        self.overlay.flash()
        if self._calibrate_next:                           # 'Set up board': carry straight on to learning the pieces
            self._calibrate_next = False
            self.log("Board found – learning the pieces…")
            QTimer.singleShot(500, self.calibrate)
        else:
            self.log("Region set. Put the board in the START position and click Calibrate.")

    def setup_board(self):
        """One click: find the board (automatically, or by dragging a rectangle), then learn the pieces."""
        self._calibrate_next = True
        self.log("Looking for the board…")
        self.auto_detect()

    def auto_detect(self):
        self.hide()
        self.overlay.hide()
        QTimer.singleShot(400, self._auto_detect)

    def _auto_detect(self):
        img, scale, (ox, oy) = B.grab_full_screen()
        res = B.find_board(img) if img is not None else None
        self.show()
        if res:
            x, y, size = res
            self.set_region(ox + x / scale, oy + y / scale, size / scale, size / scale)
        else:
            self.apply_region()
            if self._calibrate_next:
                self.log("Couldn't find the board automatically – drag a rectangle around it.")
                return self.select_region()
            self.log("Auto-detect failed (textured/themed board, or no screen permission). Use Select region….")

    def select_region(self):
        self.hide()
        self.overlay.hide()
        QTimer.singleShot(300, self._open_selector)

    def _open_selector(self):
        scr = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        self.selector = RegionSelector(scr)
        self.selector.selected.connect(self._region_selected)
        self.selector.cancelled.connect(lambda: (setattr(self, '_calibrate_next', False), self.show(), self.apply_region()))
        self.selector.show()

    def _region_selected(self, r: QRect):
        snapped = B.snap_region(r.x(), r.y(), r.width(), r.height())
        self.show()
        self.set_region(*snapped)

    def capture(self):
        if len(self.s.region) != 4:
            return None
        return B.grab_logical(*self.s.region, out=C.BOARD_PX)

    def capture_clean(self):
        """Capture with our own overlay hidden so hint arrows/frames can't be read as pieces."""
        was = self.overlay.isVisible()
        self._busy = True
        try:
            self.overlay.hide()
            QApplication.processEvents()
            time.sleep(0.2)
            QApplication.processEvents()
            return self.capture()
        finally:
            self._busy = False
            if was:
                self.overlay.show()

    def calibrate(self):
        img = self.capture_clean()
        if img is None:
            return self.log("Capture failed – set a region first (and check screen-recording permission).")
        with self.lock:
            ok, msg, wb = self.rec.calibrate(img)
        if not ok:                                   # region may be a bit loose: re-snap to the grid and retry
            B.save_debug(img, C.APP_DIR / "last_capture.png")
            x, y, w, h = B.snap_region(*self.s.region)
            if abs(x - self.s.region[0]) + abs(y - self.s.region[1]) + abs(w - self.s.region[2]) > 2:
                self.s.region = [x, y, w, h]
                img = self.capture_clean()
                with self.lock:
                    ok2, msg2, wb2 = self.rec.calibrate(img)
                if ok2:
                    ok, msg, wb = ok2, "Region re-aligned to the board grid. " + msg2, wb2
                    self.s.save()
                    self.apply_region()
        self.log(msg)
        if ok:
            with self.lock:
                self._bump()
                self.rec.save(C.TEMPLATE_FILE)
                self.tracker.reset(wb)
            self.s.white_bottom = bool(wb)
            self.s.my_color = "auto"                              # my pieces = the ones at the bottom
            self.s.save()
            self._set_side_box()
            self.apply_region()
            self.on_event({"type": "reset"})

    # ------------------------------------------------------------ scanning
    def tick(self):
        """UI thread: grab the screen and hand the picture to the scanner thread. Nothing slow happens here."""
        if self._busy:                                   # fail-safe / calibrate own the screen
            return
        if not self.rec.ready or len(self.s.region) != 4:
            return
        img = self.capture()
        if img is None:
            return self.log("Capture failed (screen-recording permission?)")
        ms = self.scanner.submit(img)                    # fast while the board changes, relaxed when it sits still
        if ms != self.scan_timer.interval():
            self.scan_timer.setInterval(ms)

    def on_scanned(self, rep):
        """UI thread: a scan finished on the scanner thread."""
        if self._busy or rep["epoch"] != self.epoch:     # from before a fail-safe / reset / calibration: ignore
            return
        try:
            if rep["ev"]:
                self.on_event(rep["ev"])
            elif rep["bad"] and rep["bad"] <= self._near_hints() and self._suppress != rep["key"]:
                self._suppress = rep["key"]              # only blame the hints if the mismatch is next to them
                self.refresh()
                self.log("Scan was disturbed next to the hint arrows – hiding the on-board arrows for this "
                         "position (the companion board still shows them).")
            if rep["learned"]:
                self.log("Learned a new look for a piece (glow/ring) – recognition improved.")
            self._scan_ms = rep["ms"] if self._scan_ms is None else 0.9 * self._scan_ms + 0.1 * rep["ms"]
            txt = f"<b>Tracking:</b> {rep['status']} · scan ≈ {max(5, round(self._scan_ms * 200) * 5)} ms"
            if txt != getattr(self, "_status_txt", None):        # avoid re-laying-out 16x per second
                self._status_txt = txt
                self.status_lbl.setText(txt)
        except Exception as e:
            self.log(f"Scan error: {e!r}")

    @locked
    def on_event(self, ev):
        self.analysis = self.rating = None
        if ev["type"] in ("flip", "reset", "resync"):
            if self.s.white_bottom != bool(self.tracker.white_bottom):
                self.s.white_bottom = bool(self.tracker.white_bottom)
                self._follow_bottom()                    # board turned round -> my pieces are the ones at the bottom now
            self.s.white_bottom = bool(self.tracker.white_bottom)
        if ev["type"] == "move":
            self.request(ev["prev"], ev["move"])
        else:
            self.request()
        self.refresh()

    # ------------------------------------------------------------ manual controls
    def _set_side_box(self):
        self.side_box.blockSignals(True)
        self.side_box.setCurrentIndex({"auto": 0, "white": 1, "black": 2}.get(self.s.my_color, 0))
        self.side_box.blockSignals(False)

    def _follow_bottom(self):
        """If I picked a colour explicitly, my pieces are the ones at the bottom of the board (Auto always is)."""
        if self.s.my_color != "auto":
            self.s.my_color = "white" if self.tracker.white_bottom else "black"
        self._set_side_box()
        self.s.save()

    def on_side(self, i):
        """'I play' box: Auto, or White/Black = which way up the board is on screen."""
        if i == 0:
            self.s.my_color = "auto"
            self.s.save()
            return self.refresh()
        self.s.my_color = ("white", "black")[i - 1]
        self.on_orientation(i == 1)

    @locked
    def on_orientation(self, v):
        self._bump()
        self.tracker.white_bottom = self.s.white_bottom = v
        self._follow_bottom()
        if self.grid:
            self.sync()
        else:
            self.analysis = None
            self.request()
            self.refresh()

    @locked
    def sync(self):
        if not self.grid:
            return self.log("Nothing scanned yet.")
        self._bump()
        ev = self.tracker.sync_from_grid(self.grid, None, unsure=self.unsure, prefer=self.mine())
        self.log(self.tracker.status)
        if ev:
            self.on_event(ev)

    def _bump(self):
        """The game state was rewritten by the user: scans that started before this are stale."""
        self.epoch += 1
        self.scanner.reset()

    def _wipe(self):
        """Forget everything derived from the old game: hints, ratings, scan debounce, arrow suppression."""
        self.analysis = self.rating = None
        self.markers, self.covered, self._suppress = [], frozenset(), None
        self.scanner.reset()
        self.overlay.set_markers([], self.tracker.white_bottom)

    def _still_picture(self, timeout=1.5):
        """(grid, unsure) of the board once two consecutive fresh captures agree (animations finished)."""
        prev, grid, unsure_now = None, None, set()
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            QApplication.processEvents()
            img = self.capture()
            if img is None:
                return None, set()
            with self.lock:
                self.rec.reset_cache()                   # analyse every square from scratch
                grid = self.rec.recognize(img)
                unsure_now = set(self.rec.last_unsure)
            if grid == prev:
                break
            prev = grid
            time.sleep(C.SCAN_MS / 1000)
        return grid, (unsure_now if grid is not None else set())

    def failsafe(self, turn=None):
        """Fix / re-scan: forget everything (tracker, hints, engine caches, both engine processes), look at the board
        again - retrying for a few seconds if the first reading isn't a legal position - and restart the hints from
        the position on screen. `turn` (White/Black) overrides the side-to-move guess."""
        if self._busy:
            return
        if not self.rec.ready or len(self.s.region) != 4:
            return self.log("Set up the board first: click Set up board.")
        self.head_lbl.setText("Re-scanning the board…")
        self.log("Re-scanning the board…")
        was, ev, grid, unsure = self.overlay.isVisible(), None, None, set()
        self._busy = True                                # the scan timer pauses: nothing else may touch tracker/recognizer
        self.overlay.hide()
        try:
            self._wipe()
            self.engine.reset()                          # fresh Stockfish (and Maia) while we look at the board
            QApplication.processEvents()
            time.sleep(0.2)                              # let the overlay actually disappear from the screen
            deadline = time.monotonic() + C.FAILSAFE_SECONDS
            while True:
                grid, unsure = self._still_picture()
                if grid is None:
                    return self.log("Capture failed – check the region and screen-recording permission.")
                with self.lock:
                    self._bump()
                    ev = self.tracker.hard_resync(grid, turn, unsure, prefer=self.mine())
                if ev or time.monotonic() > deadline:
                    break
                time.sleep(0.15)                         # glow / hover effect may clear: look again
        finally:
            self._busy = False
            if was:
                self.overlay.show()
            with self.lock:
                self.grid, self.unsure = grid, unsure
                self._bump()
                self._wipe()
        self.log(self.tracker.status)
        if ev:
            self.on_event(ev)
        else:                                            # couldn't read it: keep the old game, but don't leave the engine idle
            self.request()
            self.refresh()

    # ------------------------------------------------------------ settings + hotkey
    def open_settings(self):
        dlg = SettingsDialog(self.s, self, forget_learned=self.forget_learned, hotkey_is_global=self.hotkeys.is_global)
        if dlg.exec():
            self.apply_settings(dlg.values())

    def apply_settings(self, values):
        paths = (self.s.engine_path, self.s.lc0_path)
        for k, val in values.items():
            setattr(self.s, k, val)
        self.s.save()
        self.s.apply_to_config()
        self.scan_timer.setInterval(C.SCAN_MS)
        for attr, cb in self.opt_boxes.items():                  # keep the quick checkboxes in step
            cb.blockSignals(True)
            cb.setChecked(getattr(self.s, attr))
            cb.blockSignals(False)
        self.overlay.setVisible(self.s.overlay and len(self.s.region) == 4)
        self.companion.setVisible(self.s.companion)
        self.overlay.set_show_bar(self.s.eval_bar)
        self.companion.set_theme(self.s.companion_theme)
        self.companion.set_show_bar(self.s.eval_bar)
        self.apply_hotkey()
        if paths != (self.s.engine_path, self.s.lc0_path):
            self.log("Engine paths saved – restart the app to use them.")
        self.analysis = None
        self.request()
        self.refresh()

    def apply_hotkey(self):
        if not self.s.hotkey_enabled:
            return self.hotkeys.unregister()
        ok, msg = self.hotkeys.register(self.s.hotkey_swap)
        if not ok:
            self.log(f"Hotkey {self.s.hotkey_swap} isn't active: {msg}")

    @locked
    def forget_learned(self):
        self.rec.forget_learned()
        if self.rec.ready:
            self.rec.save(C.TEMPLATE_FILE)

    @locked
    def swap_turn(self):
        self._bump()
        self.tracker.set_turn(not self.tracker.board.turn)
        self.on_event({"type": "swap"})

    @locked
    def reset_game(self):
        self._bump()
        self.tracker.reset()
        self._wipe()
        self.on_event({"type": "reset"})

    def on_overlay_toggle(self):
        self.overlay.setVisible(self.s.overlay and len(self.s.region) == 4)
        self.refresh()

    def on_companion_toggle(self):
        self.companion.setVisible(self.s.companion)

    def mine(self):
        """My colour: remembered setting, or the side at the bottom when set to Auto."""
        c = self.s.my_color
        if c in ("white", "black"):
            return chess.WHITE if c == "white" else chess.BLACK
        return chess.WHITE if self.tracker.white_bottom else chess.BLACK

    def _near_hints(self):
        cells = set(self.covered) | {q for mv, _ in self.markers for q in (mv.from_square, mv.to_square)}
        zone = set(cells)
        for q in cells:
            zone |= set(chess.SquareSet(chess.BB_KING_ATTACKS[q]))
        return zone

    def on_option(self):
        self.refresh()

    # ------------------------------------------------------------ rendering
    @locked
    def refresh(self):
        t, a, wb = self.tracker, self.analysis, self.tracker.white_bottom
        markers = []
        ready = self.rec.ready and len(self.s.region) == 4
        if not ready:
            self.head_lbl.setText("Set up the board to begin")
        else:
            side = "White" if t.board.turn else "Black"
            self.head_lbl.setText(f"Your move ({side})" if t.board.turn == self.mine() else f"Opponent to move ({side})")
        if a and a.key == t.board.epd():
            if not self.s.only_my_turn or a.turn == self.mine():
                markers = [(c.move, c.label) for c in a.candidates]
            likely = ", ".join(f"{t.board.san(c.move)} {c.prob:.0%}" for c in a.candidates if c.prob is not None)
            self.eval_lbl.setText(f"<b>Eval:</b> {evalfmt.badge(a.eval_white)} (White's view)"
                                  + (f"<br><b>Likely at this level:</b> {likely}" if likely else ""))
        else:
            self.eval_lbl.setText("<b>Eval:</b> …" if ready else "")
        self.markers = markers
        shown = [] if self._suppress == t.board.epd() else markers
        self.covered = covered_squares(shown, wb, TRIM) if self.s.overlay else frozenset()
        self.overlay.set_markers(shown, wb)
        r = self.rating
        if r:
            self.rating_lbl.setText(f"<b>{'White' if r.mover else 'Black'} played {r.san}:</b> "
                                    f"<span style='color:{C.COLORS[r.label]}'><b>{r.label.upper()}</b></span> "
                                    f"(−{r.loss / 100:.2f})"
                                    + (f" · {r.prob:.0%} of players at this level choose it" if r.prob is not None else ""))
        else:
            self.rating_lbl.setText("")
        self.moves_lbl.setText("<b>Moves:</b> " + " ".join(t.history[-12:]) if t.history else "")
        eval_state = None
        if a and a.key == t.board.epd():
            text, kind = evalfmt.tag(r.label if r else None, a.only_move)
            eval_state = dict(cp=a.eval_white, tag=text, kind=kind)
        self.overlay.set_eval(eval_state if self.s.eval_bar else None)
        self.companion.set_state(t.board, wb, markers, (r.move, r.label) if r else None, eval_state,
                                 t.board.peek() if t.board.move_stack else None)

    def closeEvent(self, e):
        self.hotkeys.unregister()
        self.scanner.stop()
        if self.scanner.dirty:
            self.scanner.save_now()
        self.s.save()
        self.engine.stop()
        self.overlay.close()
        self.companion.close()
        QApplication.quit()


def main():
    if "--version" in sys.argv:
        return print(C.VERSION)
    if "--selftest" in sys.argv:                        # used by the build to prove a packaged copy works
        import selftest
        log = Path(sys.executable).parent / "selftest.log" if getattr(sys, "frozen", False) else None
        sys.exit(selftest.run(log))
    app = QApplication(sys.argv)
    w = Helper()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
