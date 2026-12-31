# cenima-cli

**Browse movies, series, and anime, play with mpv + fzf, and download safely from your terminal.**

An interactive Python CLI for catalog discovery, playback, managed downloads,
resume progress, and Arabic-friendly terminal use.

<p>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0-only-blue" alt="License"></a>
  <img src="https://img.shields.io/badge/python-3.9+-3776AB?logo=python&logoColor=white" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey" alt="Platforms">
</p>

Original author: [np4abdou1](https://github.com/np4abdou1)
Collaborator: [Abdelilah Elgallati](https://github.com/AbdelilahElgallati)

## Preview

<p align="center">
  <img src="docs/assets/preview.jpg" alt="cenima-cli welcome screen" width="100%">
</p>

## Highlights

- Classic ASCII art welcome screen with native `fzf` picker (and `RichPicker` fallback)
- Movies, seasons, episodes, and latest-added catalogs
- `/browse` for top rated, Netflix, movies, series, Asian and anime lists, and `/menu` for every action
- Rating, year, length, genres and cast above each title
- The next episode offered on the home screen after you finish one
- Movie collections, such as every Jumanji film together, in release order
- Mark an episode, a whole season or a movie as watched
- Mark a show's intro once and later episodes skip it
- A short setup on first run that can install missing programs after asking
- Choose the quality for streaming and downloads, with file sizes where the server lists them
- Automatic change to the next server, continuing at the same position
- Resume watching from the home screen, and recent watch history
- Managed offline library and Watch Later
- Built-in yt-dlp downloads, optional aria2c, and guarded IDM handoff
- Episode shortcuts for play, single download, and selective batch download; configurable 1–3 concurrent transfers
- Direct/HLS proxy with headers and range-aware resume
- FFprobe and disk-space completion safeguards
- Arabic and Unicode filename preservation
- Short commands, fuzzy title ranking, and keyboard-first navigation
- Redacted rotating diagnostics, settings export/import, and `/doctor`

## Installation

### Quick Install Script

**Linux / macOS:**

```sh
curl -fsSL https://raw.githubusercontent.com/np4abdou1/cenima-cli/main/install.sh | bash
```

**Windows (PowerShell):**

```powershell
irm https://raw.githubusercontent.com/np4abdou1/cenima-cli/main/install.ps1 | iex
```

Or from a cloned repository:

```sh
git clone https://github.com/np4abdou1/cenima-cli.git
cd cenima-cli
./install.sh
```

The installer creates an isolated virtual environment, installs `cenima-cli` with download support, links `cinema-cli` / `cenima-cli` / `cenima`, and checks for native tools (`mpv`, `fzf`, `ffmpeg`).

### Manual Setup

#### Windows

Install Python and mpv, then run:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[download]"
mpv --version
cinema-cli
```

If scripts are not on `PATH`, launch directly:

```powershell
.\.venv\Scripts\cinema-cli.exe
```

### Linux

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[download]"
sudo apt install mpv ffmpeg
.venv/bin/cinema-cli
```

### macOS

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[download]"
brew install mpv ffmpeg yt-dlp
.venv/bin/cinema-cli
```

The first start opens a short setup: it shows which programs are missing, and asks for
your preferred quality and download folder. A program is only installed after you agree
to the command shown (`winget` on Windows, `brew` on macOS, `pip` for yt-dlp). On Linux
the command to run is shown instead. `/setup` opens it again. Use `/doctor` to check Python,
mpv, yt-dlp, FFmpeg, ffprobe, aria2c, config directory, and download directory.

## Run

From the repository root:

```powershell
python -m pip install -e ".[download]"
cinema-cli
```

Available launchers:

```text
cinema-cli
cenima-cli
cenima
python main.py
```

Check the version or environment without starting the TUI:

```text
cinema-cli --version
cinema-cli --doctor
cinema-cli --help
cinema-cli --export-settings <path>
cinema-cli --import-settings <path>
```

## Search and navigation

Search by title, select a result, then choose a season or episode. `Enter`
selects, arrow keys navigate, `/` filters the current list, and `Esc` or `b`
returns while in a menu. Inside text fields, `b` remains ordinary text.

| Command | Shortcut | Purpose |
| --- | --- | --- |
| `/menu` | `/m` | Every action in one list |
| `/browse` | `/b` | Top rated, Netflix, movies, series, Asian and anime |
| `/collections` | | Movie series, such as all Jumanji films |
| `/history` | `/h` | Recent watch history |
| `/continue` | `/c` | Continue the latest title, or its next episode |
| `/1` `/2` `/3` | | Continue a title listed on the home screen |
| `/library` | `/l` | Play, re-download, or remove downloaded shows and movies |
| `/downloads` | `/d` | Live progress, retry, cancel, clean up |
| `/watch-later` | `/wl` | Saved titles |
| `/last-eps` | `/le` | Latest episode additions |
| `/last-mv` | `/lm` | Latest movie additions |
| `/settings` | `/s` | Streaming, player, subtitles, downloads, theme, privacy, backup |
| `/doctor` | `/do` | Check for problems and fix missing programs |
| `/setup` | | Setup assistant |
| `/folder` | `/f` | Open the media folder |
| `/theme` | `/theme` | Terminal theme |
| `/export-settings` | `/x` | Export redacted settings |
| `/import-settings` | `/i` | Import validated settings |

The app stays on one full-screen page, and long lists scroll inside it. Facts above a
title are in English because many terminals cannot draw Arabic correctly; **Open page in
browser** shows the story on the site.

Exact and close matches come first. When nothing matches, similar titles are
suggested, so `yelowstone` finds Yellowstone. `↑` on the search line recalls earlier
searches, and closing a title returns to the results. If the site has moved, the
search is repeated at its new address.

## Quality and servers

**Play** starts at once in the quality saved in `/settings`. **Play with another
quality** lists what the title really offers. In an episode list, `Ctrl+O` opens the
same choices. If a title does not have the saved quality, the nearest lower one is
used, or the lowest available when there is none, and the player says so.

When a server fails, the next working one starts by itself. A video closed before its
end can continue at the same position in another quality or on another server. Quality
cannot be changed while the video is still playing. File hosts that only offer browser
downloads are not listed.

## Watched marks and intros

In an episode list, `w` marks the selected episode as watched or not watched. `Ctrl+O`
also marks every episode up to it, or the whole season. A movie has the same action on its page.

To skip an intro, press `F6` in the player where it starts and `F7` where it ends. Later
episodes of that show skip it, and `F5` goes back if you want to see it. When an intro starts
at a different time in each episode, choose **Only when I press F5** under `Ctrl+O` → **Skip
intro**; `F5` then jumps ahead by the intro's length. Keys you have bound in mpv yourself are kept.

## Downloads

The built-in engine uses yt-dlp through a header-preserving loopback proxy.
aria2c is optional for direct files, while IDM is a guarded Windows handoff.
HLS and signed/header-protected streams remain on the supervised built-in route.

Downloads provide:

- One bounded background worker
- Persistent SQLite queue
- Per-item cancellation and retry
- Source-isolated partial files
- Validator-aware resume
- Disk-space preflight and headroom checks
- FFprobe duration/video-packet validation
- SHA-256 completion metadata
- Redacted diagnostics

In the live view, `r` retries, `c` cancels and `x` removes the highlighted item.
Files are verified in a hidden staging folder and appear in the media folder only
when complete; their temporary data is then removed. **Clean up leftover download
data** in `/downloads` clears fragments left by older versions after confirmation.
**Download with another quality** works for one title or a whole selection of episodes.
The library shows the quality each finished file really has.

The library groups episodes by show and offers the next downloaded episode after
playback. `Ctrl+O` opens options: show in folder, delete, remove, or download again.
Files on a disconnected drive stay listed until the drive returns.

Downloads remain paused or recoverable after application exit. The app does not
promise that an externally delegated IDM download is complete or managed.

## Configuration and diagnostics

State is stored in:

- `~/.config/cenima-cli/config.json`
- `~/.config/cenima-cli/history.json`
- `~/.config/cenima-cli/searches.json`
- `~/.config/cenima-cli/watch_later.json`
- `~/.config/cenima-cli/next_up.json`
- `~/.config/cenima-cli/intros.json`
- `~/.config/cenima-cli/media.sqlite3`
- `~/.config/cenima-cli/logs/cenima.log`

The diagnostic log rotates at 2 MB with three backups. URLs, secrets, cookies,
authorization values, and user paths are redacted before writing.

Settings are checked when loaded and imported, and one invalid value does not affect
the others. Extra mpv options can be added in `/settings`; they are never exported or
imported, because mpv options can run scripts. History and searches can be turned off
or cleared under **Privacy**.

Use `/doctor` or `cinema-cli --doctor` to display the environment and log location.

## Development

```sh
python -m pip install -e ".[download,dev]"
python -m pytest -q
python -m build
python -m twine check dist/*
```

Live provider checks are opt-in and are not part of the default unit suite.
Keep `tests/` and useful `tools/` in source control. Generated caches, virtual
environments, build output, wheels, egg metadata, logs, local database files,
and downloaded qualification media are not pull-request source.

## License

GPL-3.0-only. See [LICENSE](LICENSE).
