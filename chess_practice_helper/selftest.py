"""`ChessPracticeHelper.exe --selftest`: proves a freshly built/installed copy really works, headless.

Checks that every bundled library loads (numpy, scipy, python-chess, Qt), that the board recogniser calibrates and reads a
synthetic board, that the tracker plays a few moves and that the Qt windows can be created. Writes `selftest.log` (a
windowed .exe has no console) and returns the process exit code: 0 = all good."""
import os
import sys
import traceback
from pathlib import Path


def run(log_path=None):
    lines, ok = [], True

    def step(name, fn):
        nonlocal ok
        try:
            lines.append(f"ok    {name}: {fn() or ''}")
        except Exception:
            ok = False
            lines.append(f"FAIL  {name}\n{traceback.format_exc()}")

    def libs():
        import chess, numpy, scipy.ndimage            # noqa: E401
        import PySide6
        return f"python-chess {chess.__version__}, numpy {numpy.__version__}, PySide6 {PySide6.__version__}"

    def recognizer():
        import board_parser as B
        import selftest_recognizer as S
        rec = B.PieceRecognizer()
        good, msg, wb = rec.calibrate(S.board(S.start(True), jit=0.5))
        assert good and wb, msg
        pos = {(7, 4): "K", (0, 4): "k", (4, 3): "Q", (3, 5): "n"}
        grid = rec.recognize(S.board(pos, jit=1.0))
        wrong = [(rc, s, grid[rc[0]][rc[1]]) for rc, s in pos.items() if grid[rc[0]][rc[1]] != s]
        assert not wrong, f"misread: {wrong}"
        return "calibrated and read a test board"

    def tracker():
        import chess
        from game_state import GameTracker
        b, t = chess.Board(), GameTracker()
        for san in ("e4", "e5", "Nf3", "Nc6", "Bb5"):
            b.push_san(san)
            grid = [[None] * 8 for _ in range(8)]
            for sq, p in b.piece_map().items():
                grid[7 - chess.square_rank(sq)][chess.square_file(sq)] = p.symbol()
            t.update(grid)
        assert t.board.piece_map() == b.piece_map(), t.status
        return "tracked 5 moves"

    def qt():
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        import config as C
        from hotkeys import parse_hotkey
        from overlay import CompanionBoard, OverlayWindow
        from settings_dialog import SettingsDialog
        app = QApplication.instance() or QApplication([])
        SettingsDialog(C.Settings())
        import chess
        OverlayWindow()
        board = CompanionBoard("icy")                    # the themed board: marble textures, glass pieces, eval bar
        board.set_state(chess.Board(), True, [], eval_state=dict(cp=135, tag="?!", kind="inaccurate"))
        img = board.grab().toImage()
        assert img.width() > 100 and img.pixel(img.width() // 2, img.height() // 2) != 0
        parse_hotkey(C.Settings().hotkey_swap)
        return "windows can be created"

    for name, fn in (("libraries", libs), ("recognizer", recognizer), ("tracker", tracker), ("qt", qt)):
        step(name, fn)
    text = "\n".join(lines) + f"\n{'SELFTEST PASSED' if ok else 'SELFTEST FAILED'}\n"
    if log_path:
        Path(log_path).write_text(text, encoding="utf-8")
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
