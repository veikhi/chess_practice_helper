"""The Settings screen. It edits a copy: nothing changes until OK, and values() hands the result back."""
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
                               QKeySequenceEdit, QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout)
from PySide6.QtCore import QUrl

import config as C
import hotkeys
import updater


class _Result(QObject):
    done = Signal(str, str, str)          # state, message, url


class SettingsDialog(QDialog):
    def __init__(self, s, parent=None, forget_learned=None, hotkey_is_global=False):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(460)
        self._forget, self._url = forget_learned, ""
        self._res = _Result()
        self._res.done.connect(self._update_result)
        L = QVBoxLayout(self)

        # ---- hints
        g = QGroupBox("Hints")
        f = QFormLayout(g)
        self.overlay = QCheckBox("Show hints on the board")
        self.companion = QCheckBox("Show the companion board window")
        self.only_my_turn = QCheckBox("Only show hints on my turn")
        self.eval_bar = QCheckBox("Show the eval bar (badge: M3 / +4.2, tag: ?! ? ?? !)")
        self.theme = QComboBox()
        self.theme.addItem("Icy glass", "icy")
        self.theme.addItem("Classic", "classic")
        self.topn = QSpinBox()
        self.topn.setRange(1, 8)
        self.minprob = QSpinBox()
        self.minprob.setRange(1, 50)
        self.minprob.setSuffix(" %")
        for w in (self.overlay, self.companion, self.only_my_turn, self.eval_bar):
            f.addRow(w)
        f.addRow("Companion board style", self.theme)
        f.addRow("Human-like hints: moves to consider", self.topn)
        f.addRow("…a move must be at least this likely", self.minprob)
        L.addWidget(g)

        # ---- scanning
        g = QGroupBox("Board scanning")
        f = QFormLayout(g)
        self.scan = QSpinBox()
        self.scan.setRange(30, 250)
        self.scan.setSingleStep(10)
        self.scan.setSuffix(" ms")
        self.scan.setToolTip("How often the screen is read. Lower = reacts faster (bullet), higher = lighter on the CPU.")
        self.learn = QCheckBox("Learn new piece looks while playing (check glows, selection rings…)")
        self.idle = QCheckBox("Slow the scan down while the board isn't changing (saves CPU)")
        self.castling = QCheckBox("After a re-scan, assume castling is still possible")
        self.castling.setToolTip("The screen can't show castling rights. With this on, they're assumed for any king and rook "
                                 "that still stand on their home squares (rights lost in a game the app tracked stay lost).")
        row = QHBoxLayout()
        self.forget_btn = QPushButton("Forget learned looks")
        self.forget_btn.clicked.connect(self._forget_clicked)
        self.forget_btn.setEnabled(forget_learned is not None)
        row.addWidget(self.forget_btn)
        row.addStretch()
        f.addRow("Scan every", self.scan)
        f.addRow(self.idle)
        f.addRow(self.learn)
        f.addRow(self.castling)
        f.addRow(row)
        L.addWidget(g)

        # ---- hotkey
        g = QGroupBox("Hotkey")
        f = QFormLayout(g)
        self.hk_on = QCheckBox("Enable the “swap whose move it is” hotkey")
        self.hk = QKeySequenceEdit()
        self.hk.setMaximumSequenceLength(1)
        self.hk_msg = QLabel()
        self.hk_msg.setStyleSheet("color: #c0392b;")
        note = QLabel("Works in any window." if hotkey_is_global else
                      "Only works while this app's window is in front on this system (global hotkeys are Windows-only).")
        note.setStyleSheet("color: gray;")
        f.addRow(self.hk_on)
        f.addRow("Key", self.hk)
        f.addRow(note)
        f.addRow(self.hk_msg)
        L.addWidget(g)

        # ---- engines & updates
        g = QGroupBox("Engines and updates")
        f = QFormLayout(g)
        self.sf = self._path_row(f, "Stockfish", "Leave empty to find/download it automatically")
        self.lc0 = self._path_row(f, "lc0 (Maia)", "Leave empty to find/download it automatically")
        self.repo = QLineEdit()
        self.repo.setPlaceholderText("owner/name  (your GitHub repository)")
        row = QHBoxLayout()
        self.upd_btn = QPushButton("Check for updates")
        self.upd_btn.clicked.connect(self._check_updates)
        self.dl_btn = QPushButton("Open download page")
        self.dl_btn.setVisible(False)
        self.dl_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self._url)))
        row.addWidget(self.upd_btn)
        row.addWidget(self.dl_btn)
        row.addStretch()
        self.upd_msg = QLabel(f"Version {C.VERSION}")
        self.upd_msg.setWordWrap(True)
        f.addRow("Update source", self.repo)
        f.addRow(row)
        f.addRow(self.upd_msg)
        L.addWidget(g)

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
                              | QDialogButtonBox.StandardButton.RestoreDefaults)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        bb.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(lambda: self.load(C.Settings()))
        L.addWidget(bb)
        self.load(s)

    # ---- helpers
    def _path_row(self, form, label, hint):
        row, edit = QHBoxLayout(), QLineEdit()
        edit.setPlaceholderText(hint)
        b = QPushButton("Browse…")
        b.clicked.connect(lambda: edit.setText(QFileDialog.getOpenFileName(self, f"Choose {label}")[0] or edit.text()))
        row.addWidget(edit)
        row.addWidget(b)
        form.addRow(label, row)
        return edit

    def load(self, s):
        self.overlay.setChecked(s.overlay)
        self.companion.setChecked(s.companion)
        self.only_my_turn.setChecked(s.only_my_turn)
        self.eval_bar.setChecked(s.eval_bar)
        self.theme.setCurrentIndex(max(0, self.theme.findData(s.companion_theme)))
        self.idle.setChecked(s.idle_throttle)
        self.topn.setValue(s.maia_topn)
        self.minprob.setValue(round(s.maia_min_prob * 100))
        self.scan.setValue(s.scan_ms)
        self.learn.setChecked(s.learn)
        self.castling.setChecked(s.assume_castling)
        self.hk_on.setChecked(s.hotkey_enabled)
        from PySide6.QtGui import QKeySequence
        self.hk.setKeySequence(QKeySequence(s.hotkey_swap))
        self.sf.setText(s.engine_path)
        self.lc0.setText(s.lc0_path)
        self.repo.setText(s.update_repo)
        self.hk_msg.setText("")

    def hotkey_text(self):
        return self.hk.keySequence().toString(self.hk.keySequence().SequenceFormat.PortableText)

    def values(self):
        return dict(overlay=self.overlay.isChecked(), companion=self.companion.isChecked(),
                    only_my_turn=self.only_my_turn.isChecked(), eval_bar=self.eval_bar.isChecked(),
                    companion_theme=self.theme.currentData(), idle_throttle=self.idle.isChecked(), maia_topn=self.topn.value(),
                    maia_min_prob=self.minprob.value() / 100, scan_ms=self.scan.value(), learn=self.learn.isChecked(),
                    assume_castling=self.castling.isChecked(), hotkey_enabled=self.hk_on.isChecked(),
                    hotkey_swap=self.hotkey_text(), engine_path=self.sf.text().strip(), lc0_path=self.lc0.text().strip(),
                    update_repo=self.repo.text().strip())

    def _accept(self):
        if self.hk_on.isChecked():
            try:
                hotkeys.parse_hotkey(self.hotkey_text())
            except ValueError as e:
                self.hk_msg.setText(f"Hotkey: {e}")
                return
        for edit, what in ((self.sf, "Stockfish"), (self.lc0, "lc0")):
            if edit.text().strip() and not Path(edit.text().strip()).exists():
                self.hk_msg.setText(f"{what} path doesn't exist: {edit.text().strip()}")
                return
        self.accept()

    def _forget_clicked(self):
        if self._forget:
            self._forget()
            self.forget_btn.setText("Forgotten ✓")

    def _check_updates(self):
        self.upd_msg.setText("Checking…")
        self.dl_btn.setVisible(False)
        repo = self.repo.text().strip()
        threading.Thread(target=lambda: self._res.done.emit(*updater.check(repo, C.VERSION)), daemon=True).start()

    def _update_result(self, state, msg, url):
        self.upd_msg.setText(msg)
        self._url = url
        self.dl_btn.setVisible(state == "newer")
