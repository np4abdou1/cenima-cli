# cenima-cli

**Browse movies, series, and anime, play with mpv + fzf, and download safely from your terminal.**

An interactive Python CLI for catalog discovery, playback, managed downloads,
resume progress, and Arabic-friendly terminal use. Choose where films come from: TopCinema,
Internet Archive, or the videos you already have.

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

- Three providers to choose from with `/provider`: TopCinema, Internet Archive and your own video folders
- Search movies, series and anime, with suggestions for misspelled titles
- `/browse` for top rated, Netflix, Asian and anime lists, plus the latest additions
- `/popular`, `/best`, `/decades` and `/surprise` to discover films on Internet Archive
- Movie collections in release order
- Rating, year, length, genres and cast above each title

**Watch**

- Choose the quality, with file sizes where the server lists them
- Automatic change to the next server when one fails
- Resume where you stopped, or start the next episode from the home screen
- Mark episodes, seasons and movies as watched
- Mark a show's intro once and later episodes skip it; anime intros can be found online
- Subtitles in the language you choose, with Internet Archive and your own videos: found online without an
  account or key, inside the file, or beside it

**Download**

- One episode, a selection or a movie, with 1–3 downloads at a time
- Built-in yt-dlp engine, optional aria2c, and guarded IDM handoff
- Direct/HLS proxy with headers and range-aware resume
- FFprobe and disk-space completion safeguards
- Subtitle files saved beside the video, for the providers that take subtitles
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

A short setup shows which programs are missing, then asks for your provider, preferred
quality and download folder, and for a subtitle language if the provider takes subtitles. A program is only installed after you agree to the command shown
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
| `/provider` | `/p` | Choose where films and series come from |
| `/browse` | `/b` | Lists of the provider you use: top rated, Netflix, series, anime and more |
| `/collections` | | Movie series, such as all Jumanji films |
| `/archive` | `/a` | Use Internet Archive and show its lists |
| `/videos` | `/vi` | Use your own video files and show them |
| `/popular` | | Internet Archive: what most people watch this month |
| `/best` | | Internet Archive: films with the best ratings |
| `/surprise` | | Internet Archive: a film that viewers liked, chosen at random |
| `/decades` | | Internet Archive: films from the 1910s to the 1970s |
| `/last-eps` | `/le` | Latest episode additions |
| `/last-mv` | `/lm` | Latest movie additions |
| `/continue` | `/c` | Continue the latest title, or its next episode |
| `/1` `/2` `/3` | | Continue a title listed on the home screen |
| `/history` | `/h` | Recent watch history |
| `/watch-later` | `/wl` | Saved titles |
| `/library` | `/l` | Play, re-download, or remove downloaded shows and movies |
| `/downloads` | `/d` | Live progress, retry, cancel, clean up |
| `/folder` | `/f` | Open the media folder |
| `/settings` | `/s` | Provider, streaming, player, subtitles, downloads, theme, privacy, backup |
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

Intros of anime can be skipped without marking them. The app asks once, when you open the first anime
episode; later you can change it under **Streaming** in `/settings`. The times come from
[AniSkip](https://api.aniskip.com/api-docs), where viewers share them, so new or little-known anime may have none
yet. An intro you marked yourself always wins. If an anime is not recognised, press `o` on an episode, open
**Skip intro** and choose **Wrong title or episode?**. Titles are matched with [Kitsu](https://kitsu.io) and
[anime-lists](https://github.com/Fribb/anime-lists) (Open Database License).

## Providers

A provider is the place films and series come from. Choose one with `/provider`, or in `/settings`.
Searches, lists, streams and downloads then use only that one, until you choose another.

| Provider | What it has | Subtitles |
| --- | --- | --- |
| **TopCinema** (default) | Recent films and series | Arabic, in the picture. The app adds no others |
| **Internet Archive** | Older films and series that are free to share | You choose: online, or those of the video |
| **My videos** | Files you already have | You choose: inside the file, beside it, or online |

`/last-eps`, `/last-mv` and `/collections` need lists that only TopCinema has, so they are hidden with the
other two. In the same way, `/popular`, `/best`, `/surprise` and `/decades` appear only with Internet Archive.
`/browse` shows what each provider has.

History, Watch Later and the library keep everything you saved. A title from another provider shows its
name, and still opens where it came from.

## Internet Archive

[Internet Archive](https://archive.org) has comedies, film noir,
science fiction, silent films, cartoons and classic series. These videos have no Arabic text in the
picture, so you can choose any subtitle language, or none. Playing, resuming, downloads, history
and Watch Later work as for every other title. No account or key is needed.

- **Not sure what to watch?** Try `/popular`, `/best`, `/surprise` or `/decades`.
- It has mostly older films. Only items with a license that allows sharing are shown, and the title
  page names the license and the source.
- Some videos bring their own subtitles: open **Subtitles** and choose **Subtitles that came with
  this video**. Those written by a computer are marked, because they have mistakes.
- The service is slow. A list can take half a minute the first time.

## My videos

This provider plays films and series you already have on this computer or on a USB disk. Choose a folder once,
for example `D:\Movies`. The app reads names such as `Dune.2021.1080p.mkv` and `Show.S01E02.mkv`, and
groups episodes by show. Search, resume and history work as usual, and so do the
next episode and Watch Later.

- **Your files are only read.** The app never moves, renames or deletes anything in these folders.
- **Subtitles** can come from inside the file, from a file beside it, or from the online search.
- The app cannot see whether a video has Arabic text in the picture. If a folder's videos do, open
  **My video folders** and say so; other subtitles are then shown above that text.
- When a name has no year, the app may ask once which title it is before it searches for subtitles.
- Files smaller than 1 MB, samples and trailers are not listed.

## Subtitles

These options appear with Internet Archive and My videos. TopCinema videos already have Arabic text in
the picture, so the app shows them as they are.

- **For every video:** choose a language under **Subtitles** in `/settings` and turn on **Find
  subtitles online**, or answer the question in `/setup`. The video starts at once and the
  subtitles appear a moment later.
- **For one video:** open **Subtitles** on a film's page, or press `o` on an episode. You can pick
  a language and release, use a file on your computer, or turn subtitles off. The next episodes
  of a show keep the language you picked.
- **For downloads:** once **Find subtitles online** is on, the app asks which languages to save
  beside the video, for example `Title S01E01.en.srt`. They also work offline and in other
  players. Choose **My subtitle languages** or **None** under **Downloads** in `/settings` to stop
  the question. If a language is not found, the video is still downloaded and `/downloads` says so.
- **For videos you already have:** in `/library`, press `o` on a video and open **Subtitles**, or
  press `o` on a show and choose **Find subtitles for all episodes**.

If the text comes too early or too late, press `z` or `Z` in the player; the delay is remembered
for that video. When the app is not sure which title or episode a page is about, it asks once
instead of guessing.

Searching is off until you turn it on. It sends only the title's name and number to public
services (Cinemeta, TVmaze, Wikidata and the OpenSubtitles service for Stremio). If that one does not
answer, a second service with the same files is used. Adverts are removed from downloaded subtitles; the
names of the translators stay.

## Downloads

Press `d` for one episode or `m` for several. **Download with another quality** works
for one title or a whole selection. Downloads continue in the background while you use
the app, and unfinished ones can be resumed after it closes.

Files are verified in a hidden staging folder and appear in the media folder only
when complete; their temporary data is then removed. **Clean up leftover download
data** in `/downloads` clears fragments left by older versions after confirmation.

### Library

`/library` groups episodes by show, shows the quality each finished file really has, and
offers the next downloaded episode after playback. `o` opens options: subtitles, show in
folder, delete, remove, or download again. Subtitle files named like a video are moved and
deleted with it. Files on a disconnected drive stay listed until the drive returns.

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
| `title_ids.json` | The IMDb number of each page |
| `subtitle_choices.json` | Subtitles you picked, and their delay |
| `folders.json` | The folders under My videos |
| `archive/` | Answers of Internet Archive, removed after 60 unused days |
| `subtitles/` | Downloaded subtitles and answers, removed after 60 unused days |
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

### Adding a provider

1. Write a class in `cenima/providers/` based on `Provider` in `base.py`, which describes every operation.
2. Say what it can do: its `features`, its `/browse` lists, and whether its videos have text in the picture.
3. Add it to `PROVIDERS` in `cenima/providers/__init__.py`.
4. Test it with the shared checks in `tests/provider_contract.py`, as `tests/test_archive.py` does.

The screens, subtitles, downloads, history and library then work with it. A provider should need no account or
key.

Live provider checks are opt-in and are not part of the default unit suite.
Keep `tests/` and useful `tools/` in source control. Generated caches, virtual
environments, build output, wheels, egg metadata, logs, local database files,
and downloaded qualification media are not pull-request source.

## License

GPL-3.0-only. See [LICENSE](LICENSE).
