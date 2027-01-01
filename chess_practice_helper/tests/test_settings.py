import pytest

pytest.importorskip("PySide6")
from PySide6.QtGui import QKeySequence               # noqa: E402
from PySide6.QtWidgets import QApplication           # noqa: E402

import config as C                                    # noqa: E402
from settings_dialog import SettingsDialog            # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def restore_config():
    saved = {k: getattr(C, k) for k in ("MAIA_TOPN", "MAIA_MIN_PROB", "SCAN_MS", "RESYNC_AFTER", "LEARN_ENABLED",
                                         "RESYNC_ASSUME_CASTLING", "IDLE_THROTTLE")}
    yield
    for k, v in saved.items():
        setattr(C, k, v)


def test_dialog_round_trips_every_setting(qapp):
    s = C.Settings(overlay=False, companion=False, only_my_turn=False, maia_topn=3, maia_min_prob=0.1, scan_ms=90,
                   learn=False, assume_castling=False, hotkey_enabled=False, hotkey_swap="Ctrl+Shift+F9",
                   update_repo="me/mine", eval_bar=False, companion_theme="classic", idle_throttle=False)
    d = SettingsDialog(s)
    v = d.values()
    assert (v["overlay"], v["companion"], v["only_my_turn"], v["maia_topn"], v["scan_ms"], v["learn"]) == \
           (False, False, False, 3, 90, False)
    assert v["maia_min_prob"] == pytest.approx(0.1) and v["assume_castling"] is False
    assert v["hotkey_enabled"] is False and v["hotkey_swap"] == "Ctrl+Shift+F9" and v["update_repo"] == "me/mine"
    assert v["eval_bar"] is False and v["companion_theme"] == "classic" and v["idle_throttle"] is False


def test_changes_only_apply_on_ok_and_defaults_can_be_restored(qapp):
    d = SettingsDialog(C.Settings())
    d.topn.setValue(2)
    d.scan.setValue(120)
    assert d.values()["maia_topn"] == 2 and d.values()["scan_ms"] == 120
    d.load(C.Settings())                                  # what "Restore Defaults" does
    assert d.values()["maia_topn"] == 5 and d.values()["scan_ms"] == 60


def test_a_bad_hotkey_keeps_the_dialog_open_with_a_reason(qapp):
    d = SettingsDialog(C.Settings())
    d.hk_on.setChecked(True)
    d.hk.setKeySequence(QKeySequence("S"))                # a bare letter would block typing it everywhere
    d._accept()
    assert d.result() == 0 and "Ctrl, Alt or Shift" in d.hk_msg.text()
    d.hk.setKeySequence(QKeySequence("Ctrl+Alt+S"))
    d._accept()
    assert d.result() == 1


def test_a_missing_engine_path_is_reported(qapp):
    d = SettingsDialog(C.Settings())
    d.sf.setText("/no/such/stockfish")
    d._accept()
    assert d.result() == 0 and "doesn't exist" in d.hk_msg.text()


def test_apply_to_config_clamps_and_updates_the_derived_values():
    C.Settings(maia_topn=99, maia_min_prob=0.9, scan_ms=5, learn=False, assume_castling=False).apply_to_config()
    assert C.MAIA_TOPN == 8 and C.MAIA_MIN_PROB == 0.5 and C.SCAN_MS == 30
    assert C.RESYNC_AFTER == int(C.RESYNC_SECONDS * 1000 / 30) and not C.LEARN_ENABLED and not C.RESYNC_ASSUME_CASTLING


def test_forget_button_calls_back(qapp):
    called = []
    d = SettingsDialog(C.Settings(), forget_learned=lambda: called.append(1))
    d._forget_clicked()
    assert called == [1]
