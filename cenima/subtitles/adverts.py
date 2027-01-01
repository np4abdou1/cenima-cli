"""Removing adverts from subtitles. Only lines that are certainly adverts go: words such as "VIP", "sync" or
"translate" are also said in films. Who translated the text is not an advert, so those lines stay."""
import html
import re

# Names of subtitle sites. Nobody says them in a film.
SITES = re.compile(r'''open\s?subtitles|osdb\.link|addic7ed|tv-?subtitles\.net|subscene\.com|podnapisi|isubdb|wikisubtitles|subsfactory
    |subspedia|italianshare|italiansubs|argenteam|legendas\.tv|semlimites|dvd4arab|xvidfilm|dac-fansub|translatorsincsubs
    |tusubtitulo|subdivx|sous-titres\.eu|turkcealtyazi|divxplanet|subtitleseeker|swsub\.com|subdl\.com|subsource
    |\byts\.\w{2}\b|\byify\b''', re.I | re.X)
PHRASES = re.compile(r'''advertise\ your\ product\ or\ brand|support\ us\ and\ become\ (?:a\ )?vip|to\ remove\ all\ ads
    |please\ rate\ this\ subtitle|help\ other\ users\ to\ choose|watch\ (?:any\ video\ online|full\ hd\ movies)
    |with\ subtitles\ for\ free|subtitles\ search\ by\ drag|^\W*subtitles?\ downloaded\ (?:from|with)\b
    |\d\ usd/month''', re.I | re.X)
# A line that is nothing but an address. It can be part of a film, so it only counts near the start and the end.
ADDRESS = re.compile(r'''\W*(?:(?:https?://|www\.)\S+|[\w.+-]+\s?@[\w-]+(?:\s?\.\s?\w+)+
    |(?:twitter|facebook|instagram|telegram)\b\W*\S+)\W*''', re.I | re.X)
EDGE = 5  # Cues from the start and the end
TIMING = re.compile(r'\d+:\d\d[,.]\d+\s*-->')
MARKS = re.compile('[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]')


def _visible(line):
    return ' '.join(MARKS.sub('', re.sub(r'<[^>]*>|\{[^}]*\}', '', html.unescape(line))).split())


def _keep(lines, edge):
    """The lines of one cue that are not adverts."""
    shown = [_visible(line) for line in lines]
    advert = [bool(SITES.search(line) or PHRASES.search(line)) for line in shown]
    if edge or any(advert):
        advert = [known or bool(ADDRESS.fullmatch(line)) for known, line in zip(advert, shown)]
    for number in range(len(lines) - 1):
        # "Follow us on:" belongs to the address below it.
        advert[number] = advert[number] or (advert[number + 1] and shown[number].endswith(':'))
    kept = [line for line, known in zip(lines, advert) if not known]
    return kept if any(re.search(r'\w', _visible(line)) for line in kept) or not any(advert) else []


def without_adverts(text, ending):
    """The same subtitles without advert lines. Timing and all other text stay as they are."""
    plain = text.replace('\r\n', '\n').replace('\r', '\n')
    cleaned = _ass(plain) if ending == 'ass' else _blocks(plain)
    return text if cleaned == plain else cleaned


def _blocks(text):
    # The backup service puts its own name in front of the real file.
    text = re.sub(r'\AWEBVTT\b.{0,600}?\n(?=WEBVTT\b)', '', text, flags=re.S)
    blocks = re.split(r'\n[ \t]*\n+', text)
    cues = [number for number, block in enumerate(blocks) if TIMING.search(block)]
    result, left = list(blocks), 0
    for position, number in enumerate(cues):
        lines = blocks[number].split('\n')
        start = next(index for index, line in enumerate(lines) if TIMING.search(line)) + 1
        kept = _keep(lines[start:], position < EDGE or position >= len(cues) - EDGE)
        result[number] = '\n'.join(lines[:start] + kept) if kept or not lines[start:] else None
        left += result[number] is not None
    return '\n\n'.join(block for block in result if block is not None) if left and result != blocks else text


def _ass(text):
    lines = text.split('\n')
    cues = [number for number, line in enumerate(lines) if line.startswith('Dialogue:') and line.count(',') >= 9]
    result, left = list(lines), 0
    for position, number in enumerate(cues):
        *fields, words = lines[number].split(',', 9)
        parts = re.split(r'\\[Nn]', words)
        kept = _keep(parts, position < EDGE or position >= len(cues) - EDGE)
        if len(kept) < len(parts):
            result[number] = ','.join(fields + ['\\N'.join(kept)]) if kept else None
        left += result[number] is not None
    return '\n'.join(line for line in result if line is not None) if left else text
