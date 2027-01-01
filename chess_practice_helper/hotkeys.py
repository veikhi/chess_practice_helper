"""One global hotkey: swap whose move it is.

Windows: the system's RegisterHotKey (via ctypes - no extra packages, no admin rights) works whichever window has focus.
macOS / Linux: global hotkeys need extra permissions/libraries, so a normal Qt shortcut is used instead; it only reacts
while this app's window is focused (the settings screen says so).
"""
import ctypes
import re
import sys
import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012
_MODS = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT, "meta": MOD_WIN, "win": MOD_WIN}
_NAMED = {"space": 0x20, "tab": 0x09, "return": 0x0D, "enter": 0x0D, "esc": 0x1B, "escape": 0x1B, "backspace": 0x08,
          "ins": 0x2D, "insert": 0x2D, "del": 0x2E, "delete": 0x2E, "home": 0x24, "end": 0x23, "pgup": 0x21, "pgdown": 0x22,
          "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28}


def parse_hotkey(text):
    """'Ctrl+Alt+S' -> (modifier bits, Windows virtual-key code). Raises ValueError with a readable reason."""
    parts = [p.strip().lower() for p in re.split(r"\+(?=.)", (text or "").strip()) if p.strip()]
    if not parts:
        raise ValueError("No key chosen")
    key, mods = parts[-1], 0
    for p in parts[:-1]:
        if p not in _MODS:
            raise ValueError(f"Unknown modifier '{p}'")
        mods |= _MODS[p]
    if key in _MODS:
        raise ValueError("Pick a key as well as the modifier")
    if re.fullmatch(r"f([1-9]|1\d|2[0-4])", key):
        vk = 0x70 + int(key[1:]) - 1
    elif len(key) == 1 and key.isalnum():
        vk = ord(key.upper())
    elif key in _NAMED:
        vk = _NAMED[key]
    else:
        raise ValueError(f"Unsupported key '{key}'")
    if not mods and not re.fullmatch(r"f\d+", key):
        raise ValueError("Add Ctrl, Alt or Shift (a bare letter would stop you typing it anywhere)")
    return mods, vk


class WindowsBackend:
    """RegisterHotKey + a message loop on a helper thread. `user32`/`kernel32` can be replaced for tests."""
    is_global = True

    def __init__(self, callback, user32=None, kernel32=None):
        self.callback = callback
        self.user32 = user32 or ctypes.windll.user32
        self.kernel32 = kernel32 or ctypes.windll.kernel32
        self._thread, self._tid = None, None

    def register(self, mods, vk):
        self.unregister()
        ready, result = threading.Event(), {}
        self._thread = threading.Thread(target=self._loop, args=(mods, vk, ready, result), daemon=True)
        self._thread.start()
        ready.wait(5)
        if not result.get("ok"):
            self._thread = None
            return False, result.get("error", "Windows refused the hotkey (another program may already use it)")
        return True, ""

    def _loop(self, mods, vk, ready, result):
        from ctypes import wintypes
        self._tid = self.kernel32.GetCurrentThreadId()
        if not self.user32.RegisterHotKey(None, 1, mods | MOD_NOREPEAT, vk):
            result["error"] = "Windows refused the hotkey - another program probably uses it already"
            ready.set()
            return
        result["ok"] = True
        ready.set()
        msg = wintypes.MSG()
        try:
            while self.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    self.callback()
        finally:
            self.user32.UnregisterHotKey(None, 1)

    def unregister(self):
        if self._thread and self._thread.is_alive():
            self.user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            self._thread.join(2)
        self._thread = None


class QtBackend:
    """In-app shortcut: only fires while a window of this app has focus."""
    is_global = False

    def __init__(self, callback, widget):
        self.callback, self.widget, self._sc = callback, widget, None

    def register(self, mods, vk, text=""):
        self.unregister()
        self._sc = QShortcut(QKeySequence(text), self.widget)
        self._sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self._sc.activated.connect(self.callback)
        return True, ""

    def unregister(self):
        if self._sc is not None:
            self._sc.setEnabled(False)
            self._sc.deleteLater()
            self._sc = None


class HotkeyManager(QObject):
    triggered = Signal()          # emitted on the GUI thread

    def __init__(self, widget, backend=None):
        super().__init__(widget)
        cb = self.triggered.emit      # Signal.emit from another thread is queued onto the GUI thread
        self.backend = backend or (WindowsBackend(cb) if sys.platform.startswith("win") else QtBackend(cb, widget))
        self.sequence = ""

    @property
    def is_global(self):
        return self.backend.is_global

    def register(self, sequence):
        """-> (ok, message). Replaces any previous hotkey."""
        try:
            mods, vk = parse_hotkey(sequence)
        except ValueError as e:
            return False, str(e)
        args = (mods, vk, sequence) if isinstance(self.backend, QtBackend) else (mods, vk)
        ok, msg = self.backend.register(*args)
        self.sequence = sequence if ok else ""
        return ok, msg

    def unregister(self):
        self.backend.unregister()
        self.sequence = ""
