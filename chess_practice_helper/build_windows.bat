@echo off
rem One-click build of the Windows app. Needs Python 3.12 (python.org).
rem Run it from INSIDE the unzipped project folder (the one containing main.py and requirements.txt).
rem Result: dist\ChessPracticeHelper\ChessPracticeHelper.exe  (zip the whole folder to share it)
cd /d "%~dp0"
if not exist requirements.txt goto :wrongfolder
if not exist packaging\chess_helper.spec goto :wrongfolder
if not exist main.py goto :wrongfolder
echo === Creating build environment...
py -3.12 -m venv .venv-build || (echo Python 3.12 not found. Install it from python.org and try again. & pause & exit /b 1)
call .venv-build\Scripts\activate
python -m pip install --upgrade pip >nul
pip install -r requirements.txt pyinstaller || (echo Install failed. & pause & exit /b 1)
echo === Building...
pyinstaller --noconfirm packaging\chess_helper.spec || (echo Build failed. & pause & exit /b 1)
echo === Checking the build...
dist\ChessPracticeHelper\ChessPracticeHelper.exe --selftest
if exist dist\ChessPracticeHelper\selftest.log type dist\ChessPracticeHelper\selftest.log
echo.
echo Done: dist\ChessPracticeHelper\ChessPracticeHelper.exe
pause
exit /b 0

:wrongfolder
echo.
echo This script is in the wrong place: %~dp0
echo It needs to sit in the project folder, next to main.py, requirements.txt and the "packaging" folder.
echo.
echo Fix: unzip chess_practice_helper.zip (right-click ^> Extract All), open the extracted
echo "chess_practice_helper" folder, and run build_windows.bat from there.
echo.
pause
exit /b 1
