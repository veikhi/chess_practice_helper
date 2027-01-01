# PyInstaller recipe for the Windows (and, for testing, Linux/macOS) app:  pyinstaller packaging/chess_helper.spec
# Builds a *folder* app (dist/ChessPracticeHelper/): starts in about a second and triggers fewer antivirus false
# alarms than a single self-extracting .exe. Zip the folder to share it.
import os

from PyInstaller.utils.hooks import collect_submodules

root = os.path.abspath(os.path.join(SPECPATH, ".."))

a = Analysis(
    [os.path.join(root, "main.py")],
    pathex=[root],
    hiddenimports=["selftest", "selftest_recognizer"] + collect_submodules("scipy.ndimage"),
    excludes=["tkinter", "matplotlib", "IPython", "pytest", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
              "PySide6.QtWebEngineQuick", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.Qt3DCore", "PySide6.QtCharts",
              "PySide6.QtDataVisualization", "PySide6.QtMultimedia", "PySide6.QtPdf", "PySide6.QtSql", "PySide6.QtTest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="ChessPracticeHelper", console=False, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="ChessPracticeHelper")
