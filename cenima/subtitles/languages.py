"""Subtitle languages, and the track to prefer inside a video."""

import re

# Names shown to the user. Text in the app is English because many terminals cannot draw the others.
NAMES = {
    'ar': 'Arabic', 'en': 'English', 'fr': 'French', 'es': 'Spanish', 'de': 'German', 'tr': 'Turkish',
    'pt': 'Portuguese', 'it': 'Italian', 'bg': 'Bulgarian', 'bn': 'Bengali', 'bs': 'Bosnian', 'cs': 'Czech',
    'da': 'Danish', 'el': 'Greek', 'et': 'Estonian', 'fa': 'Persian', 'fi': 'Finnish', 'he': 'Hebrew',
    'hi': 'Hindi', 'hr': 'Croatian', 'hu': 'Hungarian', 'id': 'Indonesian', 'ja': 'Japanese', 'ko': 'Korean',
    'ku': 'Kurdish', 'ms': 'Malay', 'nl': 'Dutch', 'no': 'Norwegian', 'pl': 'Polish', 'ro': 'Romanian',
    'ru': 'Russian', 'sk': 'Slovak', 'sl': 'Slovenian', 'sq': 'Albanian', 'sr': 'Serbian', 'sv': 'Swedish',
    'th': 'Thai', 'uk': 'Ukrainian', 'ur': 'Urdu', 'vi': 'Vietnamese', 'zh': 'Chinese',
}
# Offered in the settings.
MAIN = ('ar', 'en', 'fr', 'es', 'de', 'tr', 'pt', 'it')
_CODES = {
    'ara': 'ar', 'eng': 'en', 'fre': 'fr', 'fra': 'fr', 'spa': 'es', 'spl': 'es', 'ger': 'de', 'deu': 'de',
    'tur': 'tr', 'por': 'pt', 'pob': 'pt', 'ita': 'it', 'bul': 'bg', 'ben': 'bn', 'bos': 'bs', 'cze': 'cs',
    'ces': 'cs', 'dan': 'da', 'gre': 'el', 'ell': 'el', 'est': 'et', 'per': 'fa', 'fas': 'fa', 'fin': 'fi',
    'heb': 'he', 'hin': 'hi', 'hrv': 'hr', 'hun': 'hu', 'ind': 'id', 'jpn': 'ja', 'kor': 'ko', 'kur': 'ku',
    'may': 'ms', 'msa': 'ms', 'dut': 'nl', 'nld': 'nl', 'nor': 'no', 'nob': 'no', 'pol': 'pl', 'rum': 'ro',
    'ron': 'ro', 'rus': 'ru', 'slo': 'sk', 'slk': 'sk', 'slv': 'sl', 'alb': 'sq', 'sqi': 'sq', 'srp': 'sr',
    'scc': 'sr', 'swe': 'sv', 'tha': 'th', 'ukr': 'uk', 'urd': 'ur', 'vie': 'vi', 'chi': 'zh', 'zho': 'zh',
    'zht': 'zh', 'zhe': 'zh',
}
_CODES.update({name.casefold(): code for code, name in NAMES.items()})


def normalize_language(value):
    """'ara', 'Arabic' and 'ar-EG' -> 'ar'. A code without a short form is kept whole."""
    value = str(value or '').strip().casefold()
    if value in _CODES:
        return _CODES[value]
    value = re.split(r'[-_]', value)[0]
    return _CODES.get(value, value if re.fullmatch('[a-z]{2,3}', value) else '')


def language_name(code):
    if code == 'und':
        return 'Unknown language'
    return NAMES.get(normalize_language(code)) or str(code or 'Unknown').upper()


def track_in(tracks, language):
    """The subtitle track of a video in exactly this language, or None. Full subtitles win over "only signs"."""
    wanted = normalize_language(language)
    found = [track for track in tracks or () if isinstance(track, dict) and track.get('type') == 'sub' and wanted
             and normalize_language(track.get('lang') or track.get('language')) == wanted]
    return next((track for track in found if not track.get('forced')), found[0] if found else None)


def select_subtitle_track(tracks, preferred='ar'):
    usable = [track for track in tracks if track.get('type') == 'sub']
    if not usable:
        return None
    exact = track_in(usable, preferred)
    if exact:
        return exact
    wanted = normalize_language(preferred)
    for track in usable:
        title = str(track.get('title') or '').lower()
        if wanted and wanted in title:
            return track
    return usable[0]


def mpv_subtitle_args(preferred='ar', second=''):
    languages = [code for code in (normalize_language(preferred), normalize_language(second)) if code]
    if languages:
        order = list(dict.fromkeys(languages + ['en', 'eng', 'und']))
        return [f"--slang={','.join(order)}", '--sub-auto=fuzzy']
    return ['--sub-auto=fuzzy']
