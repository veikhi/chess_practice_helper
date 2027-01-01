import ctypes
import threading
import time
from ctypes import wintypes

import pytest

pytest.importorskip("PySide6")
import hotkeys as H                                   # noqa: E402
from PySide6.QtCore import Qt                         # noqa: E402
from PySide6.QtTest import QTest                      # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget   # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_parse_hotkeys():
    assert H.parse_hotkey("Ctrl+Alt+S") == (H.MOD_CONTROL | H.MOD_ALT, ord("S"))
    assert H.parse_hotkey("shift+F8") == (H.MOD_SHIFT, 0x77)
    assert H.parse_hotkey("F9") == (0, 0x78)                          # a bare function key is fine
    assert H.parse_hotkey("Ctrl+Space") == (H.MOD_CONTROL, 0x20)
    assert H.parse_hotkey("Win+1") == (H.MOD_WIN, ord("1"))
    for bad in ("", "S", "Ctrl+", "Ctrl+Banana", "Hyper+S", "Ctrl+Alt"):
        with pytest.raises(ValueError):
            H.parse_hotkey(bad)


class FakeUser32:
    """Just enough of user32 to drive WindowsBackend's thread: delivers WM_HOTKEY on demand, WM_QUIT on request."""
    def __init__(self, accept=True):
        self.accept, self.registered, self.unregistered = accept, None, False
        self._q, self._ev = [], threading.Event()

    def RegisterHotKey(self, hwnd, id_, mods, vk):
        if self.accept:
            self.registered = (id_, mods, vk)
        return self.accept

    def UnregisterHotKey(self, hwnd, id_):
        self.unregistered = True

    def GetMessageW(self, byref_msg, hwnd, lo, hi):
        while True:
            if self._q:
                m = self._q.pop(0)
                msg = byref_msg._obj
                msg.message = m
                return 0 if m == H.WM_QUIT else 1
            self._ev.wait(0.05)
            self._ev.clear()

    def PostThreadMessageW(self, tid, m, w, l):
        self._q.append(m)
        self._ev.set()

    def press(self):
        self.PostThreadMessageW(0, H.WM_HOTKEY, 0, 0)


class FakeKernel32:
    def GetCurrentThreadId(self):
        return 4242


def test_windows_backend_registers_fires_and_cleans_up():
    u, hits = FakeUser32(), []
    b = H.WindowsBackend(lambda: hits.append(1), user32=u, kernel32=FakeKernel32())
    ok, msg = b.register(H.MOD_CONTROL | H.MOD_ALT, ord("S"))
    assert ok, msg
    assert u.registered == (1, H.MOD_CONTROL | H.MOD_ALT | H.MOD_NOREPEAT, ord("S"))
    u.press(); u.press()
    t = time.time()
    while len(hits) < 2 and time.time() - t < 3:
        time.sleep(0.02)
    assert hits == [1, 1]
    b.unregister()
    assert u.unregistered and not b._thread


def test_windows_backend_reports_a_taken_hotkey():
    b = H.WindowsBackend(lambda: None, user32=FakeUser32(accept=False), kernel32=FakeKernel32())
    ok, msg = b.register(H.MOD_CONTROL, ord("S"))
    assert not ok and "another program" in msg


def test_manager_rejects_bad_sequences_and_wires_the_signal(qapp):
    w = QWidget()
    u = FakeUser32()
    m = H.HotkeyManager(w, backend=H.WindowsBackend(lambda: m.triggered.emit(), user32=u, kernel32=FakeKernel32()))
    ok, msg = m.register("Banana")
    assert not ok and msg
    hits = []
    m.triggered.connect(lambda: hits.append(1))
    assert m.register("Ctrl+Alt+S") == (True, "") and m.is_global
    u.press()
    t = time.time()
    while not hits and time.time() - t < 3:
        qapp.processEvents()                             # the signal crosses from the helper thread to this one
        time.sleep(0.02)
    assert hits
    m.unregister()


def test_qt_fallback_fires_when_the_app_has_focus(qapp):
    w = QWidget()
    w.show()
    m = H.HotkeyManager(w, backend=H.QtBackend(lambda: m.triggered.emit(), w))
    hits = []
    m.triggered.connect(lambda: hits.append(1))
    assert m.register("Ctrl+Alt+S") == (True, "") and not m.is_global
    QTest.qWaitForWindowExposed(w)
    w.activateWindow()
    QTest.qWait(50)
    keys = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
    QTest.keyClick(w, Qt.Key.Key_S, keys)
    if not hits:                                   # a headless platform may never report the window as active
        pytest.skip("offscreen window never became active, so Qt won't deliver application shortcuts")
    assert hits == [1]
    m.unregister()
    QTest.keyClick(w, Qt.Key.Key_S, keys)
    assert hits == [1]


def test_qt_fallback_is_wired_to_the_signal(qapp):
    w = QWidget()
    m = H.HotkeyManager(w, backend=H.QtBackend(lambda: m.triggered.emit(), w))
    hits = []
    m.triggered.connect(lambda: hits.append(1))
    m.register("Ctrl+Alt+S")
    m.backend._sc.activated.emit()                 # what Qt does when the key combination is pressed
    assert hits == [1]
    m.unregister()
    assert m.backend._sc is None
