# cenima-cli

**Browse movies, series, and anime, play with mpv + fzf, and download safely from your terminal.**

An interactive Python CLI for catalog discovery, playback, managed downloads,
resume progress, and Arabic-friendly terminal use.

<p>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-GPL--3.0--only-blue" alt="License"></a>
  <img src="https://img.shields.io/badge/python-3.9+-3776AB?logo=python&logoColor=white" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey" alt="Platforms">
</p>

Original author: [np4abdou1](https://github.com/np4abdou1)<br>
Collaborator: [Abdelilah Elgallati](https://github.com/AbdelilahElgallati)

## Preview

<p align="center">
  <img src="docs/assets/preview.jpg" alt="cenima-cli welcome screen" width="100%">
</p>

## Highlights

**Find something to watch**

- Search movies, series and anime, with suggestions for misspelled titles
- `/browse` for top rated, Netflix, Asian and anime lists, plus the latest additions
- Movie collections in release order
- Rating, year, length, genres and cast above each title

**Watch**

- Choose the quality, with file sizes where the server lists them
- Automatic change to the next server when one fails
- Resume where you stopped, or start the next episode from the home screen
- Mark episodes, seasons and movies as watched
- Mark a show's intro once and later episodes skip it

**Download**

- One episode, a selection or a movie, with 1–3 downloads at a time
- Built-in yt-dlp engine, optional aria2c, and guarded IDM handoff
- Direct/HLS proxy with headers and range-aware resume
- FFprobe and disk-space completion safeguards
- Offline library grouped by show, and Watch Later
- Arabic and Unicode filename preservation

**Easy to use**

- Classic ASCII art welcome screen with native `fzf` lists (and a built-in list when `fzf` is missing)
- Every action in `/menu`, with the available keys shown above each list
- A short setup on first run, and `/doctor` to find and fix problems
- Settings with export and import, and redacted rotating diagnostics

## Installation

You need Python 3.9 or newer. The app also uses these programs:

| Program | Purpose |
| --- | --- |
| `mpv` | Plays the videos |
| `ffmpeg` (with `ffprobe`) | Needed for downloads |
| `yt-dlp` | Needed for downloads; included in the steps below |
| `fzf` | Optional: faster lists |
| `aria2c` | Optional: direct downloads |

### Quick install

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
./install.sh     # Windows: .\install.ps1
```

The installer creates an isolated virtual environment, installs `cenima-cli` with
download support, and makes the `cinema-cli`, `cenima-cli` and `cenima` commands
available. On Linux and macOS it also lists missing programs.

### Manual setup

Run these from a cloned repository.

**Windows:**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[download]"
.\.venv\Scripts\cinema-cli.exe
```

**Linux (Debian/Ubuntu):**

```sh
sudo apt install mpv ffmpeg fzf
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[download]"
.venv/bin/cinema-cli
```

**macOS:**

```sh
brew install mpv ffmpeg fzf
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[download]"
.venv/bin/cinema-cli
```

### First start

A short setup shows which programs are missing, then asks for your preferred quality
and download folder. A program is only installed after you agree to the command shown
(`winget` on Windows, `brew` on macOS, `pip` for yt-dlp). On Linux the command to run is
shown instead. `/setup` opens it again.

### Updating

The home screen tells you when a new version is available, and `/update` shows the command
for your system. It is the same as in **Quick install** and keeps your settings, history and
library. The check asks GitHub for the latest release at most twice a day and can be turned
off under **General** in `/settings`.

## Run

```text
cinema-cli
```

`cenima-cli`, `cenima` and, from the repository, `python main.py` do the same.

Start with a title, or continue where you stopped:

```text
cenima "dune"
cenima --continue
```

| Option | Purpose |
| --- | --- |
| `<title>` | Search for a title at once |
| `--continue` | Continue the latest title, or its next episode |
| `--help` | List the options |
| `--version` | Show the version |
| `--doctor` | Check the environment |
| `--no-animation` | Disable animations |
| `--export-settings <path>` | Export settings to a file |
| `--import-settings <path>` | Import settings from a file |

## Search and navigation

Type a title on the home screen, select a result, then choose a season or episode. Type
`/menu` to see everything else.

### Commands

| Command | Shortcut | Purpose |
| --- | --- | --- |
| `/menu` | `/m` | Every action in one list |
| `/browse` | `/b` | Top rated, Netflix, movies, series, Asian and anime |
| `/collections` | | Movie series, such as all Jumanji films |
| `/last-eps` | `/le` | Latest episode additions |
| `/last-mv` | `/lm` | Latest movie additions |
| `/continue` | `/c` | Continue the latest title, or its next episode |
| `/1` `/2` `/3` | | Continue a title listed on the home screen |
| `/history` | `/h` | Recent watch history |
| `/watch-later` | `/wl` | Saved titles |
| `/library` | `/l` | Play, re-download, or remove downloaded shows and movies |
| `/downloads` | `/d` | Live progress, retry, cancel, clean up |
| `/folder` | `/f` | Open the media folder |
| `/settings` | `/s` | Streaming, player, subtitles, downloads, theme, privacy, backup |
| `/theme` | | Terminal theme |
| `/export-settings` | `/x` | Export settings |
| `/import-settings` | `/i` | Import settings |
| `/setup` | | Setup assistant |
| `/doctor` | `/do` | Check for problems and fix missing programs |
| `/update` | | See if a newer version is available |
| `/version` | `/v` | Version and license |
| `/help` | `/?` | Commands and keys |

### Keys

| Key | Where | Purpose |
| --- | --- | --- |
| `Enter` / `Esc` | Everywhere | Select / go back |
| `↑` `↓` | Lists | Move; on the search line, `↑` recalls earlier searches |
| `/` | Lists with letter keys | Filter the list; in other `fzf` lists, just type |
| `o` | Episodes, library | More actions |
| `w` | Episodes, seasons | Mark as watched or not watched |
| `d` | Episodes | Download |
| `m` | Episodes | Select several to download: `Tab` selects one, `a` selects all |
| `r` `c` `x` | Live downloads | Retry, cancel, remove |
| `F6` `F7` | Player | Mark where an intro starts and ends |
| `F5` | Player | Skip the intro, or go back after a skip |

The app stays on one full-screen page, and long lists scroll inside it. Facts above a
title are in English because many terminals cannot draw Arabic correctly; **Open page in
browser** shows the story on the site.

Exact and close matches come first. When nothing matches, similar titles are
suggested, so `yelowstone` finds Yellowstone. Closing a title returns to the results.
If the site has moved, the search is repeated at its new address.

## Quality and servers

**Play** starts at once in the quality saved in `/settings`. **Play with another
quality** lists what the title really offers. In an episode list, `o` opens the
same choices. If a title does not have the saved quality, the nearest lower one is
used, or the lowest available when there is none, and the player says so.

When a server fails, the next working one starts by itself. A video closed before its
end can continue at the same position in another quality or on another server. Quality
cannot be changed while the video is still playing. File hosts that only offer browser
downloads are not listed.

## Watched marks and intros

In an episode list, `w` marks the selected episode as watched or not watched. `o` can
also mark every episode up to it, or the whole season. In a season list, `w` marks the
selected season, and one row marks the whole series. A movie has the same action on its
page.

To skip an intro, press `F6` in the player where it starts and `F7` where it ends. Later
episodes of that show skip it, and `F5` goes back if you want to see it. When an intro
starts at a different time in each episode, press `o`, open **Skip intro** and choose
**Only when I press F5**; `F5` then jumps ahead by the intro's length. Keys you have
bound in mpv yourself are kept.

## Downloads

Press `d` for one episode or `m` for several. **Download with another quality** works
for one title or a whole selection. Downloads continue in the background while you use
the app, and unfinished ones can be resumed after it closes.

Files are verified in a hidden staging folder and appear in the media folder only
when complete; their temporary data is then removed. **Clean up leftover download
data** in `/downloads` clears fragments left by older versions after confirmation.

### Library

`/library` groups episodes by show, shows the quality each finished file really has, and
offers the next downloaded episode after playback. `o` opens options: show in folder,
delete, remove, or download again. Files on a disconnected drive stay listed until the
drive returns.

### How downloads work

The built-in engine uses yt-dlp through a header-preserving loopback proxy.
aria2c is optional for direct files, while IDM is a guarded Windows handoff.
HLS and signed/header-protected streams remain on the supervised built-in route.
The app does not promise that a download handed to IDM is complete or managed.

- One background worker running 1–3 downloads at a time
- Persistent SQLite queue
- Per-item cancellation and retry
- Source-isolated partial files
- Validator-aware resume
- Disk-space preflight and headroom checks
- FFprobe duration/video-packet validation
- SHA-256 completion metadata

## Configuration and diagnostics

Everything is stored in `~/.config/cenima-cli`:

| File | Content |
| --- | --- |
| `config.json` | Settings |
| `history.json` | Watch history, positions and watched marks |
| `searches.json` | Recent searches |
| `watch_later.json` | Saved titles |
| `next_up.json` | Next episodes for the home screen |
| `update.json` | The latest version seen |
| `intros.json` | Marked intros |
| `media.sqlite3` | Download queue and library |
| `logs/cenima.log` | Diagnostic log |

Settings are checked when loaded and imported, and one invalid value does not affect
the others. Extra mpv options can be added in `/settings`; they are never exported or
imported, because mpv options can run scripts. History and searches can be turned off
or cleared under **Privacy**.

The diagnostic log rotates at 2 MB with three backups. URLs, secrets, cookies,
authorization values, and user paths are redacted before writing. `/doctor` or
`cinema-cli --doctor` shows the environment and the log location.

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
