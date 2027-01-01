"""What a video file is, from its name and the folders around it.

A wrong guess gives wrong subtitles, so a loose number only counts as an episode when the
files around it confirm that.
"""
import re
import time
from pathlib import Path
from typing import NamedTuple, Optional

TAG = re.compile(r'(?<![a-z0-9])(?:2160p|1440p|1080[pi]|720p|576p|480p|360p|240p|4k|blu-?ray|b[dr]-?rip|web-?dl|web-?rip|hdtv|'
                 r'dvd-?rip|hdrip|hdcam|x\.?26[45]|h[ .]?26[45]|hevc|xvid|divx)(?![a-z0-9])', re.I)
SOURCE = re.compile(r'(?<![a-z0-9])(blu-?ray|b[dr]-?rip|web-?dl|web-?rip|hdtv|dvd-?rip|hdrip|hdcam)(?![a-z0-9])', re.I)
HEIGHT = re.compile(r'(?<![0-9])(2160|1440|1080|720|576|480|360|240)[pi](?![a-z0-9])|(?<![a-z0-9])(4k)(?![a-z0-9])', re.I)
YEAR = re.compile(r'(?<!\d)((?:19|20)\d\d)(?![\dpix])', re.I)
CODES = (
    re.compile(r'(?<![a-z0-9])s(\d{1,2}) ?e(\d{1,3})(?: ?-? ?e(\d{1,3})|-(\d{2,3}))?(?![\dp])', re.I),
    re.compile(r'(?<![a-z0-9])(\d{1,2})x(\d{2,3})(?!\d)', re.I),
    re.compile(r'(?<![a-z])(?:season|saison) ?(\d{1,2})[ ,-]*(?:episode|ep) ?(\d{1,3})(?!\d)', re.I),
    re.compile(r'الموسم (\d{1,2})[ -]*الحلقة (\d{1,3})(?!\d)'),
)
EPISODE = re.compile(r'(?<![a-z])(?:episode|épisode|ep|الحلقة) ?(\d{1,3})(?!\d)|(?<![a-z0-9])e(\d{2,3})(?![a-z0-9])', re.I)
DASHED = re.compile(r'(?<=\S) - (\d{1,3})(?:v\d)?(?= |$|\[|\()')
SEASON = re.compile(r'^(.*?)[ -]*(?<![a-z])(?:season|saison|series|s|الموسم) ?(\d{1,2})(?![a-z0-9])', re.I)
PLAIN = ('movie', 'film', 'video', 'main')


class Name(NamedTuple):
    title: str
    year: Optional[int] = None
    season: Optional[int] = None
    episode: Optional[int] = None     # None for a film
    last: Optional[int] = None        # Two episodes in one file
    episode_title: str = ''
    height: Optional[int] = None
    quality: str = ''                 # '1080p BluRay', as written in the name


def spaced(stem):
    """Words as a person would write them: 'The.Office_US' -> 'The Office US'."""
    text = re.sub(r'^\s*\[[^\]]*\]\s*', '', str(stem))
    if ' ' not in text.strip():
        text = text.replace('.', ' ')
    return ' '.join(text.replace('_', ' ').split())


def _tidy(text):
    text = re.sub(r'[\[({][^\])}]*[\])}]?\s*$', '', text)  # An unfinished or trailing "(..."
    return ' '.join(text.strip(' -–.,:').split())


def title_and_year(text):
    """'Blade Runner 2049 2017 1080p' -> ('Blade Runner 2049', 2017); '1917' stays a name."""
    tag = TAG.search(text)
    text = text[:tag.start()] if tag and tag.start() else text
    found = [match for match in YEAR.finditer(text)
             if int(match[1]) <= time.gmtime().tm_year + 1 and text[:match.start()].strip(' -([{')]
    marked = [match for match in found if text[:match.start()].endswith(('(', '['))]
    year = (marked or found or [None])[-1]
    if year is None:
        return _tidy(text), None
    part = re.search(r'(?<![a-z])(?:cd|disc|part) ?\d(?!\d)', text[year.end():], re.I)
    return _tidy(text[:year.start()]) + (f' {part[0]}' if part else ''), int(year[1])


def _quality(text):
    height, source = HEIGHT.search(text), SOURCE.search(text)
    number = (2160 if height[2] else int(height[1])) if height else None
    return number, ' '.join(part for part in (f'{number}p' if number else '', source[1] if source else '') if part)


def _numbered_run(names):
    """'01 Pilot', '02 Home', '03 ..' without a gap, so they are episodes and not '12 Angry Men' and '300'."""
    numbers = [re.match(r'(\d{1,3})(?!\d)', name) for name in names]
    if len(names) < 3 or not all(numbers) or any(title_and_year(name)[1] for name in names):
        return False
    numbers = sorted(int(number[1]) for number in numbers)
    return numbers == list(range(numbers[0], numbers[0] + len(numbers))) and numbers[0] <= 1


def read_folder(names, folders):
    """{file name: Name} for the videos of one folder. ``folders``: names from the chosen folder down to it."""
    texts = {name: spaced(Path(name).stem) for name in names}
    own = spaced(folders[-1]) if folders else ''
    season = SEASON.match(own) if own else None
    above = spaced(folders[-2]) if len(folders) > 1 else ''
    # The chosen folder itself is usually called "Movies" or "Series", which is not a title.
    inside = len(folders) > 1
    if season:
        show = season[1].strip(' -') or above
    else:
        show = own if inside else ''
    run = not season and inside and _numbered_run(list(texts.values()))
    starts = {}
    for text in texts.values():
        for pattern in (EPISODE, DASHED):
            match = pattern.search(text)
            if match:
                key = (pattern, text[:match.start()].casefold().strip(' -'))
                starts[key] = starts.get(key, 0) + 1

    answers = {}
    for name, text in texts.items():
        height, quality = _quality(text)
        code = next((match for match in (pattern.search(text) for pattern in CODES) if match), None)
        number = last = None
        if code:
            number, where = (int(code[1]), int(code[2])), code
            last = next((int(value) for value in code.groups()[2:] if value), None)
        else:
            where = None
            for pattern in (EPISODE, DASHED):
                match = pattern.search(text)
                if match and (season or (starts[(pattern, text[:match.start()].casefold().strip(' -'))] > 1
                                         and not title_and_year(text)[1]) or (
                        pattern is DASHED and re.match(r'\s*\[', Path(name).stem))):
                    where = match
                    break
            if where is None and (season or run):
                where = re.match(r'(\d{1,3})(?!\d)', text)
            if where is not None:
                number = (int(season[2]) if season else 1, int(next(value for value in where.groups() if value)))
        if number:
            title, year = title_and_year(text[:where.start()])
            if not title:
                title, year = title_and_year(show)
            after = text[where.end():]
            tag = TAG.search(after) or YEAR.search(after)
            after = _tidy(after[:tag.start()] if tag else after)
            answers[name] = Name(title or 'Unknown', year, number[0], number[1], last, after, height, quality)
            continue
        title, year = title_and_year(text)
        if inside and len(names) == 1 and not year:
            # "Dune (2021)/Dune.mkv" and "Dune (2021)/movie.mkv"
            outer, outer_year = title_and_year(own)
            if outer and (outer_year or title.casefold() in PLAIN):
                title, year = outer, outer_year
        answers[name] = Name(title or spaced(Path(name).stem) or name, year, height=height, quality=quality)
    return answers
