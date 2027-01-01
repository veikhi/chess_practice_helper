# Chess Practice Helper

Watches a chess board on your screen, tracks the game, evaluates each position with Stockfish
(limited to roughly 1000–1300 strength) and shows move hints:

| Colour | Meaning |
|---|---|
| 🔵 Blue | Best move (engine's top line) |
| 🟢 Green | Good move (≤ 40 cp worse than best) |
| 🟡 Yellow | Inaccurate move (≤ 120 cp worse) |
| 🟠/🔴 | Only used to rate the move that was *just played* (mistake / blunder) |

Hints are drawn on a click-through overlay over the real board **and** on a companion board window.
The rating of the move just played appears in the panel and as a badge on the companion board.

> **Fair play:** this is meant for practice, bot games and reviewing your own games. Using engine
> help in rated games against humans breaks the rules of every major chess site.

## Install

1. Python 3.9+ (3.11/3.12 recommended).
2. `cd chess_practice_helper`
3. `python -m venv .venv` then activate it (`source .venv/bin/activate`, or `.venv\Scripts\activate` on Windows)
4. `pip install -r requirements.txt`
5. `python main.py`

On first start the app finds Stockfish (PATH, common folders) or **downloads the latest official
build** to `~/.chess_practice_helper/engine`. You can also install one yourself
(`brew install stockfish`, `sudo apt install stockfish`, or from stockfishchess.org).
Standalone download test: `python engine_downloader.py`.

## Use

1. Open a game (chess site, bot, app…) with the **starting position** showing.
2. Click **Set up board**. It finds the board (or asks you to drag a rectangle around it if it can't) and learns
   your piece set. You only do this once per piece theme.
3. Play. The headline says whose move it is (*Your move* / *Opponent to move*), hints appear on the board and in
   the companion window, and the panel shows the evaluation, the likely human moves and a rating of the last move.

The three buttons:

| Button | What it does |
|---|---|
| **Set up board** | Find the board + learn the pieces (start position on screen). |
| **⚠ Fix / re-scan** | Something looks wrong? It hides the hints, rescans the board (retrying for a few seconds if it can't be read as a legal position), forgets the whole old game, restarts Stockfish and Maia, and restarts the hints from the position on screen. If it still can't read the board it says exactly why and which squares, and keeps your game. The screen can't show castling rights, so after a re-scan they are inferred: allowed wherever a king and its rook still stand on their home squares (switch off in Settings). |
| **New game** | Reset the tracker to the start position. |

The **⇄** button next to the headline swaps the side to move if the app guessed wrong after a re-scan.
Playing Black needs nothing special: calibrate/flip detection works out which side is at the bottom, and the hints
are for the side at the bottom. Under **More options** you can override that (*I play: White/Black*), switch the
on-board overlay or companion window off, show hints for both sides, or use the individual board tools
(Auto-detect, Select region, Calibrate, Sync from screen).

**Premoves and cancelled moves:** a premove shown on the board (a piece of yours already moved while it's still the
opponent's turn) is *not* treated as played; the app waits, and when the opponent's reply arrives it tracks both
moves. If a move it already tracked disappears from the screen (cancelled premove, takeback) it is taken back
(up to 3 plies), keeping castling rights and the move list.

## Engine strength (1000–1300)

Stockfish's `UCI_Elo` can't go below ~1320, and `Skill Level` only affects its own `bestmove`, not
the analysis lines this app reads. So the slider maps Elo to a **depth and node limit**
(`config.search_limits`: ≈ depth 2 at 1000 → depth 5 at 1300) and also sets `UCI_LimitStrength`/`Skill Level`
where the engine allows. Shallow search means the "best" move is what a modest player-level search
finds, and evaluations are noisy in the same way. The mapping is a heuristic — edit
`search_limits`, `GOOD_LOSS`, `INACCURATE_LOSS`, `MULTIPV` in `config.py` to taste.
## Human-like hints (Maia)

Stockfish at a shallow depth still finds engine-style moves. For hints that look like what a real player of your
level would actually play, tick **Human-like hints (Maia)** under *Engine strength*.

How it works: [Maia](https://maiachess.com) is a family of neural networks trained on millions of real games, one per
rating (1100 … 1900). Run through lc0 with a single search node, a network just answers *"how likely is a player of
this rating to choose each move?"*. The slider picks the nearest net (1000 → Maia-1100, 1200 → Maia-1200, 1300 →
Maia-1300). The hints are then:

- the **most likely human moves** (up to 5, each at least 5 % likely), in order of likelihood,
- **coloured by Stockfish** exactly as before (blue/green/yellow), and **only sound moves are shown**
  (a likely move that Stockfish calls a mistake or blunder is left out; if none of the likely moves are sound you
  get the normal Stockfish hints),
- with their probabilities in the panel (*Likely at this level: e4 66 %, d4 21 %*), and the move you just played is
  rated with *"N % of players at this level choose it"* next to the usual label.

Setup is automatic when you tick the box:

| | |
|---|---|
| Maia networks (~1.3 MB each) | downloaded to `~/.chess_practice_helper/maia` on every platform |
| **Windows** | the official CPU build of lc0 (~22 MB) is downloaded and unpacked to `~/.chess_practice_helper/engine/lc0`; no admin rights, no GPU needed |
| **macOS / Linux** | lc0 has no official prebuilt binary: install it yourself (`brew install lc0`, your package manager, or build from github.com/LeelaChessZero/lc0) so that `lc0` is on your PATH, then tick the box |

It can never take the app down: if lc0 or a network is missing, can't start, or dies mid-game, the box unticks itself,
the log says why, and the normal Stockfish hints carry on. The setting is remembered between runs.
Tuning knobs (`config.py`): `MAIA_TOPN`, `MAIA_MIN_PROB`.

## Settings, hotkey, learning

Click the **⚙** next to the headline for the Settings screen: which hints to show and how many human-like moves,
scan speed, whether to learn from play, castling inference after a re-scan, the hotkey, engine paths and the update
check. Nothing changes until you press OK; *Restore Defaults* undoes everything.

- **Hotkey:** one key combination (default **Ctrl+Alt+S**) that swaps whose move it is, for the moments the app guesses
  wrong (after a re-scan, say). On Windows it works whichever window has focus (no admin rights needed); on macOS/Linux
  it only works while this app's window is in front.
- **Learning while you play:** when the app is certain which piece stands on a square but can't read it (a check glow,
  a selection or capture ring), it remembers what that looks like, so next time it reads it. A new look is only kept
  if it fixes that square and breaks no other, at most 6 per piece; they are saved with your calibration.
  *Forget learned looks* (Settings) undoes it; recalibrating also starts fresh.
- **Scanning runs in the background:** the window only grabs the screen and shows results; reading the board,
  tracking moves (including the search for moves it missed) and learning run on their own thread, so the window never
  freezes in a hectic bullet position.

## Eval bar, tags and the companion board theme

- **Eval bar:** a slim vertical bar docked to the companion board and hanging off the *left edge of the on-board
  overlay* (outside the board, so it is never scanned). White's share of the bar follows the evaluation (Lichess-style
  curve). The **badge** at the leader's end reads `+4.2`, `-0.3`, or `M3` / `-M3` for a forced mate. The **tag chip**
  at the other end shows the quality of the move just played (`?!` inaccurate, `?` mistake, `??` blunder), or `!` when
  the side to move has an *only move* (the best move beats the runner-up by 1.5 pawns or more). Switch it off in
  Settings.
- **Companion board theme:** *Icy glass* (default) is a marble-textured ice board with glass-style pieces, coordinates
  inside the squares, a cyan last-move highlight and a red glow behind a king in check; *Classic* is the plain board.
  Everything is drawn by the app (procedural textures and gradients); no artwork from any chess site is bundled.
- **Arrows:** knight moves are drawn as an **L** so they don't cut across neighbouring pieces, and arrows that leave the
  same square in the same direction (for instance two queen moves Maia suggests along one file) are fanned out into
  parallel lanes. The squares the tracker ignores are computed from exactly what is painted, including squares one arrow
  crosses that are another arrow's target.

## Scanner and board themes

The scanner reads **flat boards** (auto-detect) and **textured / glass themes** such as chess.com's icy board:
*Set up board* falls back to dragging a rectangle, and the texture-tolerant grid finder snaps it to the squares. It is
tested against a real chess.com icy/glass screenshot (`tests/data/icy_glass_board.png`; delete it if you publish the
repository, those tests then skip) and against the app's own rendering of the theme. Things worth knowing:
- Pieces are recognised by silhouette; **side** (white/black) needs brightness *and* shape to agree, with a threshold
  learned **per piece type** (kings and queens read darker than pawns). If they clearly disagree (misaligned crop,
  something drawn over the piece) the square is reported *unsure* instead of guessing a side.
- If many squares come back unreadable, the usual cause is a region that is a few pixels off: use **Set up board** again
  and drag a rectangle slightly larger than the board.
- Calibrate with a game at the **start position** in the theme you play on; after switching piece sets, calibrate again.

## Scan rate

While the board hasn't changed for 3 seconds the scan relaxes from every 60 ms to every 200 ms, and the first pixel
change snaps it straight back (the scan never relaxes while a premove is on screen or the tracker is still sorting
something out). Lower CPU use, same bullet responsiveness. Switch off in Settings.

## Windows app (no Python needed)

Double-click **`build_windows.bat`** (needs Python 3.12 installed once). It builds `dist\ChessPracticeHelper\`, runs the
app's own self-test, and leaves `ChessPracticeHelper.exe` inside; zip that folder to share it. Settings and learned
looks live in `C:\Users\<you>\.chess_practice_helper` and survive updates. `ChessPracticeHelper.exe --selftest`
checks a copy works; `--version` prints the version.

**Updating:** the app never changes itself. To get a new version either replace the folder with the new one, or (with a
GitHub repository, below) download the zip from the repository's Releases page. *Settings → Check for updates* compares
your version with the latest release and opens the download page.

## Automatic tests and releases (GitHub)

Put the project in a GitHub repository. `.github/workflows/ci.yml` then
- runs the whole test-suite on **Linux and Windows** on every push and pull request (a red cross tells you something broke);
- when you push a tag such as `v1.2.0` (after raising `VERSION` in `config.py` to match), builds the Windows app on
  GitHub's servers, self-tests it and publishes `ChessPracticeHelper-windows.zip` as a **Release**;
- has a *Run workflow* button (Actions tab) that builds the app without publishing.

Maia tests need lc0; the Linux job builds and caches it, and if that fails those tests just skip.

## Permissions & platform notes

- **macOS:** System Settings → Privacy & Security → *Screen Recording* → enable your terminal/Python,
  then restart it. Without it the capture shows only wallpaper and detection fails.
- **Windows:** no permission needed. Overlay works over windowed/borderless browsers; true
  exclusive-fullscreen games may hide it.
- **Linux:** needs X11 (or XWayland) and a compositing window manager for the transparent overlay.
  On pure Wayland, screen capture is blocked by design; use an X11 session. If the overlay
  misbehaves, disable it and use the companion board.
- Multi-monitor: auto-detect scans the primary screen; Select region works on the monitor under
  your cursor. Change the OS display scaling → re-select the region.

## How tricky cases are handled

- **Castling, en passant, promotions:** the tracker tests real legal moves (and two-move sequences
  if a frame was missed) against the screen, so these resolve naturally. Promotions need the
  promoted piece type visible; it's recognised from your calibrated templates.
- **Board flip / new game:** detected automatically (flipped picture matching the tracked position,
  or the start position reappearing). Manual toggle + Sync are always available.
- **Lost sync:** after ~1.6 s of an unexplained screen, it rebuilds from the screen. The screen can't show castling rights, so they are *inferred*: castling is assumed possible for a king and rook still on their home squares, but rights that the app saw being lost during a tracked game are never given back. En-passant rights are dropped. If castling is suggested when it isn't actually allowed, switch the inference off in Settings.
- **Piece recognition is shape-based:** a piece is identified from its silhouette alone, so it doesn't matter
  which square it is on, what colour that square is, or if it is drawn a few pixels off-centre (matching
  tolerates `SHIFT_PX` of misalignment and soft edges). Side (white/black) comes from the piece's interior
  brightness. A square is only labelled when its shape is clearly closer to one piece type than to every
  other; otherwise it is reported as *unsure* and treated as unknown rather than guessed.
- **Animations / highlights / move dots:** scans must be identical twice in a row; each square's
  background is estimated from its corners (smooth gradients included), so highlight colours don't confuse
  recognition. The small centred dots sites draw for legal moves are ignored as non-pieces.
- **Overlay vs. capture:** the overlay is visible to the scanner, so arrow bodies stop short of the
  from/to squares and squares under arrows are ignored by the tracker.
- If calibration fails it tells you how many home squares it saw and saves `~/.chess_practice_helper/last_capture.png` so you can see what was captured.
- 1 misread square is tolerated; persistent misreads → recalibrate or Sync.

## Bullet / fast games

- The screen is scanned every 60 ms. An unchanged picture costs ~0.05 ms; otherwise only squares whose pixels
  changed are re-analysed (≈0.5 ms each). The first full-board pass takes ≈25 ms. The panel shows the live
  per-scan time. The capture region is cut on exact (fractional) pixel edges so frames are identical run to run.
- If several moves happen between two stable pictures (animations, lag), the tracker reconstructs up to
  5 moves (`MAX_PLIES` in `config.py`) by searching only moves that touch squares that differ, preferring
  exact matches. Anything it still can't explain for ~1.5 s (`RESYNC_SECONDS`) triggers a re-sync.
- Piece-slide animations are ignored until the picture holds still for two scans; check-glows, premove
  highlights and move-hint rings are treated as unknown squares rather than errors.
- If it still struggles, turn off the site's piece-slide animation and extra board highlights/arrows, and
  keep the on-board overlay off (companion board only) for the most stable scanning.

## Files

| File | Role |
|---|---|
| `main.py` | Control panel, scan loop, wiring |
| `board_parser.py` | Screen grab, board auto-detect, shape-based piece recognition |
| `game_state.py` | Move inference, flip/new-game/resync logic |
| `engine_manager.py` | Stockfish thread, Elo-limited MultiPV, move rating |
| `engine_downloader.py` | Find/download/verify Stockfish |
| `overlay.py` | Click-through overlay, companion board, region selector |
| `config.py` | All thresholds (scanning, recognition, tracking), Elo→search mapping, saved settings (`~/.chess_practice_helper/`) |
| `human_model.py` | Maia policy via lc0: how likely is each move at a given rating |
| `human_downloader.py` | Find/download lc0 (Windows) and the Maia networks |
| `theme.py` | Icy/classic companion board: textures, glass pieces, eval bar painting |
| `evalfmt.py` | Eval badge / bar fill / tag text |
| `scanner.py` | Background thread: recognises the picture, runs the tracker, learns new looks |
| `settings_dialog.py` | The Settings screen |
| `hotkeys.py` | The swap-turn hotkey (global on Windows) |
| `updater.py` | "Check for updates" against GitHub releases |
| `selftest.py` | `--selftest` for packaged builds |
| `packaging/`, `build_windows.bat` | PyInstaller recipe + one-click Windows build |
| `.github/workflows/ci.yml` | Automatic tests and Windows release |
| `rules.py` | Position sanity check (rejects positions Stockfish can't load, e.g. 3 queens + 8 pawns after a misread) |
| `tests/` | `pytest tests` – engine crash-recovery, tracker, fail-safe, recognizer and a headless end-to-end GUI test (needs `requirements-dev.txt`) |
| `selftest_recognizer.py` | Synthetic-board test of the recognizer (no screen/Qt needed): `python selftest_recognizer.py` |
