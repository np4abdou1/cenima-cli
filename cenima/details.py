"""The facts shown above a title's menu, in English only.

Terminals rarely draw right-to-left text correctly, so Arabic values are
translated when they are known and left out when they are not.
"""
import re

from rich.markup import escape

GENRES = {
    'اكشن': 'Action', 'دراما': 'Drama', 'مغامرة': 'Adventure', 'مغامرات': 'Adventure', 'كوميدي': 'Comedy',
    'كوميديا': 'Comedy', 'رعب': 'Horror', 'خيال علمي': 'Sci-Fi', 'فانتازيا': 'Fantasy', 'خيال': 'Fantasy',
    'رومانسي': 'Romance', 'رومانسية': 'Romance', 'جريمة': 'Crime', 'غموض': 'Mystery', 'اثارة': 'Thriller',
    'تشويق': 'Thriller', 'وثائقي': 'Documentary', 'عائلي': 'Family', 'حربي': 'War', 'حرب': 'War',
    'تاريخي': 'History', 'تاريخ': 'History', 'رياضي': 'Sport', 'رياضة': 'Sport', 'موسيقي': 'Music',
    'موسيقى': 'Music', 'انيميشن': 'Animation', 'رسوم متحركة': 'Animation', 'سيرة ذاتية': 'Biography',
    'قصير': 'Short', 'ويسترن': 'Western', 'غربي': 'Western', 'خارق للطبيعة': 'Supernatural',
    'نفسي': 'Psychological', 'مدرسي': 'School', 'شونين': 'Shounen', 'سينين': 'Seinen', 'شوجو': 'Shoujo',
    'شريحة من الحياة': 'Slice of life', 'قوى خارقة': 'Super powers', 'سحر': 'Magic', 'ميكا': 'Mecha',
    'عسكري': 'Military', 'العاب': 'Games', 'واقعي': 'Reality', 'تلفزيون الواقع': 'Reality', 'برامج': 'Show',
    'حريم': 'Harem', 'فنون قتالية': 'Martial arts', 'شياطين': 'Demons', 'مصاصي دماء': 'Vampires',
    'انمي': 'Anime', 'كرتون': 'Animation', 'قانوني': 'Legal', 'طبي': 'Medical', 'سياسي': 'Politics', 'فضاء': 'Space',
    'استعراضي': 'Musical', 'غنائي': 'Musical', 'مسابقات': 'Game show',
}
LANGUAGES = {
    'الانجليزية': 'English', 'العربية': 'Arabic', 'الفرنسية': 'French', 'الاسبانية': 'Spanish',
    'الالمانية': 'German', 'الايطالية': 'Italian', 'التركية': 'Turkish', 'الهندية': 'Hindi',
    'الكورية': 'Korean', 'اليابانية': 'Japanese', 'الصينية': 'Chinese', 'الروسية': 'Russian',
    'البرتغالية': 'Portuguese', 'التايلاندية': 'Thai', 'الاندونيسية': 'Indonesian', 'الفارسية': 'Persian',
    'السويدية': 'Swedish', 'النرويجية': 'Norwegian', 'الدنماركية': 'Danish', 'الهولندية': 'Dutch',
    'البولندية': 'Polish', 'الفلبينية': 'Filipino', 'التاميلية': 'Tamil', 'التيلجو': 'Telugu',
    'الفنلندية': 'Finnish', 'العبرية': 'Hebrew', 'اليونانية': 'Greek', 'الفيتنامية': 'Vietnamese',
}
COUNTRIES = {
    'الولايات المتحدة الامريكية': 'United States', 'الولايات المتحدة': 'United States', 'امريكا': 'United States',
    'المملكة المتحدة': 'United Kingdom', 'بريطانيا': 'United Kingdom', 'كندا': 'Canada', 'استراليا': 'Australia',
    'فرنسا': 'France', 'المانيا': 'Germany', 'اسبانيا': 'Spain', 'ايطاليا': 'Italy', 'تركيا': 'Turkey',
    'الهند': 'India', 'كوريا الجنوبية': 'South Korea', 'كوريا': 'South Korea', 'اليابان': 'Japan',
    'الصين': 'China', 'هونج كونج': 'Hong Kong', 'هونغ كونغ': 'Hong Kong', 'تايوان': 'Taiwan', 'تايلاند': 'Thailand',
    'روسيا': 'Russia', 'المكسيك': 'Mexico', 'البرازيل': 'Brazil', 'الارجنتين': 'Argentina', 'السويد': 'Sweden',
    'النرويج': 'Norway', 'الدنمارك': 'Denmark', 'هولندا': 'Netherlands', 'بلجيكا': 'Belgium', 'بولندا': 'Poland',
    'ايرلندا': 'Ireland', 'نيوزيلندا': 'New Zealand', 'جنوب افريقيا': 'South Africa', 'اندونيسيا': 'Indonesia',
    'الفلبين': 'Philippines', 'مصر': 'Egypt', 'السعودية': 'Saudi Arabia', 'لبنان': 'Lebanon', 'سوريا': 'Syria',
    'المغرب': 'Morocco', 'تونس': 'Tunisia', 'الجزائر': 'Algeria', 'الامارات': 'UAE', 'الكويت': 'Kuwait',
    'العراق': 'Iraq', 'الاردن': 'Jordan', 'فلسطين': 'Palestine', 'فنلندا': 'Finland', 'ايسلندا': 'Iceland',
    'النمسا': 'Austria', 'سويسرا': 'Switzerland', 'اليونان': 'Greece', 'البرتغال': 'Portugal', 'التشيك': 'Czechia',
    'المجر': 'Hungary', 'ايران': 'Iran', 'فيتنام': 'Vietnam', 'سنغافورة': 'Singapore', 'ماليزيا': 'Malaysia',
    'كولومبيا': 'Colombia', 'تشيلي': 'Chile', 'اوكرانيا': 'Ukraine', 'رومانيا': 'Romania', 'لوكسمبورج': 'Luxembourg',
}


def _key(text):
    """One spelling for the letters that Arabic pages write in several ways."""
    text = re.sub('[أإآ]', 'ا', str(text)).replace('ى', 'ي').replace('ة', 'ه')
    return ' '.join(text.split())


_TABLES = {id(table): {_key(name): value for name, value in table.items()} for table in (GENRES, LANGUAGES, COUNTRIES)}


def readable(text):
    """True when a terminal can draw the text: no Arabic or Hebrew letters."""
    return bool(text) and not re.search('[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc]', str(text))


def translate(values, table):
    """English names, in order and without repeats. Unknown Arabic values are dropped."""
    names = _TABLES[id(table)]
    found = []
    for value in [values] if isinstance(values, str) else values or []:
        name = names.get(_key(value)) or (str(value).strip() if readable(value) else None)
        if name and name not in found:
            found.append(name)
    return found


def length_text(value):
    """'150 دقيقة' -> '2h 30m'."""
    match = re.search(r'\d+', str(value or ''))
    minutes = int(match.group()) if match else 0
    if not 3 <= minutes < 1000:  # The site writes 1 when it does not know.
        return ''
    hours, minutes = divmod(minutes, 60)
    return ' '.join(part for part in (f'{hours}h' if hours else '', f'{minutes}m' if minutes else '') if part)


def fact_lines(details, roomy=False):
    """Facts about one title as Rich markup: a labelled block, or three short lines."""
    details = details or {}
    rating, seasons = details.get('imdb_rating'), len(details.get('seasons') or [])
    quality, length = details.get('quality'), length_text(details.get('duration'))
    if length and details.get('type') in ('series', 'anime'):
        length += ' per episode'
    numbers = [part for part in (
        f'[#daa520]★ {rating}[/]' if rating else '', str(details.get('year') or ''), length,
        f'{seasons} seasons' if seasons > 1 else '', escape(str(quality)) if readable(quality) else '') if part]
    cast = [name for name in details.get('cast') or [] if readable(name)] if isinstance(details.get('cast'), list) else []
    rows = [(label, escape(', '.join(names))) for label, names in (
        ('Genre', translate(details.get('genres'), GENRES)[:4]),
        ('Origin', translate(details.get('country'), COUNTRIES)[:2] + translate(details.get('language'), LANGUAGES)[:2]),
        ('Cast', cast[:4])) if names]
    rows += [(label, escape(str(details[key]))) for label, key in (('License', 'licence'), ('Source', 'source')) if details.get(key)]
    if not roomy:
        return [line for line in [' · '.join(numbers)] + [value for _, value in rows] if line]
    block = [f'[dim]{label.ljust(8)}[/]{value}' for label, value in rows]
    return (['    '.join(numbers)] if numbers else []) + ([' '] if numbers and block else []) + block
