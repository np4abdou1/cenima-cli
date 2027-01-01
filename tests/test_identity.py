"""Matching a page with one title: certain, or not at all."""
from unittest.mock import patch

import pytest

from cenima import identity, public_data
from cenima.identity import (
    Candidate, TitleFinder, TitleIds, parse_episode_code, pick, plain_title, real_episode, split_year, years,
)

DUNE = [Candidate('tt0087182', 'Dune', 1984, 1984), Candidate('tt1160419', 'Dune', 2021, 2021),
        Candidate('tt15239678', 'Dune: Part Two', 2024, 2024)]
OFFICE = [Candidate('tt0386676', 'The Office', 2005, 2013), Candidate('tt0290978', 'The Office', 2001, 2003),
          Candidate('tt10193026', 'The Office', 2024, 2024)]
VIDEOS = [{'season': season, 'episode': episode} for season in (0, 1, 2, 3, 4) for episode in range(1, 11)]


def chosen(items, title, year, series=False):
    found = pick(items, title, year, series)
    return found and found.imdb


@pytest.mark.parametrize('title, year, expected', [
    ('Dune 2021', 2021, 'tt1160419'), ('Dune', 1984, 'tt0087182'), ('Dune: Part Two 2024', 2024, 'tt15239678'),
    ('Dune', 2022, 'tt1160419'),   # Released a year later in another country
    ('Dune', 2000, None), ('Dune', None, None), ('Dune Part 2', 2024, None), ('Dunes', 2021, None)])
def test_remakes_are_told_apart_by_year(title, year, expected):
    assert chosen(DUNE, title, year) == expected


def test_two_films_of_one_name_in_neighbouring_years_are_left_to_the_user():
    twins = [Candidate('tt0000001', 'Alone', 2020, 2020), Candidate('tt0000002', 'Alone', 2021, 2021)]
    assert chosen(twins, 'Alone', 2020) is None


def test_a_series_page_shows_the_year_of_its_latest_season():
    assert chosen(OFFICE, 'The Office', 2005, True) == 'tt0386676'
    assert chosen(OFFICE, 'The Office', 2012, True) == 'tt0386676'
    assert chosen(OFFICE, 'The Office 2024', 2024, True) == 'tt10193026'
    assert chosen(OFFICE, 'The Office', 2015, True) is None
    avatar = [Candidate('tt9018736', 'Avatar', 2024, 2026), Candidate('tt0417299', 'Avatar', 2005, 2008)]
    assert chosen(avatar, 'Avatar 2024', 2026, True) == 'tt9018736'
    # Both were running then.
    assert chosen([Candidate('tt0000001', 'House', 2004, 2012), Candidate('tt0000002', 'House', 2008, None)],
                  'House', 2010, True) is None


def test_numbers_in_a_name_are_not_years():
    assert split_year('Blade Runner 2049', 2017) == ('Blade Runner 2049', None)
    assert split_year('Wonder Woman 1984', 2020) == ('Wonder Woman 1984', None)
    assert split_year('1917 2019', 2019) == ('1917', 2019)
    assert split_year('2012', 2012) == ('2012', None)


def test_names_and_years_are_read_in_every_form():
    assert plain_title('Joker: Folie à Deux') == plain_title('joker folie a deux')
    assert plain_title("A Parasite's Heart") == 'a parasites heart' and plain_title('باب الحديد') == 'باب الحديد'
    assert [years(text) for text in ('2018–2024', '2018–', '2009', None)] == [
        (2018, 2024), (2018, None), (2009, 2009), (None, None)]


def test_an_arabic_name_is_found_through_wikidata(tmp_path):
    def answer(url, folder):
        if 'wbsearchentities' in url:
            assert 'language=ar' in url
            return {'search': [{'id': 'Q765535', 'match': {'text': 'باب الحديد'}}]}
        if 'wbgetentities' in url:
            return {'entities': {'Q765535': {'claims': {'P345': [{'mainsnak': {'datavalue': {'value': 'tt0051390'}}}]}}}}
        if '/meta/' in url:
            return {'meta': {'name': 'Cairo Station', 'year': '1958'}}
        return {'metas': []}
    with patch.object(identity, 'cached_json', answer):
        match, _ = TitleFinder(tmp_path).search('باب الحديد', 1958)
    assert match.imdb == 'tt0051390'


def test_one_service_being_down_is_not_the_end(tmp_path):
    def answer(url, folder):
        if 'tvmaze' in url:
            return [{'show': {'name': 'Yellowstone', 'premiered': '2018-06-20', 'ended': '2024-12-15',
                              'externals': {'imdb': 'tt4236770'}}}, {'show': {'name': 'X', 'externals': None}}]
        raise ConnectionError('down')
    with patch.object(identity, 'cached_json', answer):
        assert TitleFinder(tmp_path).search('Yellowstone', 2022, True)[0].imdb == 'tt4236770'
        with pytest.raises(ConnectionError):
            TitleFinder(tmp_path).search('Dune', 2021)


def test_episode_numbers_are_only_used_when_they_exist_elsewhere():
    assert real_episode(None, VIDEOS, 2, None, '7') == (2, 7)
    assert real_episode(None, VIDEOS, 1, None, '55') is None          # Counted through all seasons
    assert real_episode(None, VIDEOS, 2, None, '7.5') is None
    assert real_episode(None, VIDEOS, 2, None, 'OVA') is None
    assert real_episode(None, VIDEOS, 2, 'Part 2', '1') is None
    assert real_episode(None, VIDEOS, 100, None, '3', (1, 2, 3, 100)) == (4, 3)
    assert real_episode(None, VIDEOS, 100, None, '3', (1, 2, 100)) is None
    assert real_episode(None, VIDEOS, 102, 'Part 2', '3', (1, 2, 3)) is None
    assert real_episode(None, [], 1, None, '3') == (1, 3)


def test_one_correction_is_used_for_the_whole_season(tmp_path):
    ids, page = TitleIds(tmp_path / 'ids.json'), 'https://topcinema.top/series/x/'
    ids.save(page, DUNE[0])
    ids.correct_episodes(page, 102, 'Part 2', '1', 4, 17)
    # The same page at a new address of the site.
    saved = ids.get('https://topcinemaa.cc/series/x')
    assert real_episode(saved, VIDEOS, 102, 'Part 2', '3') == (4, 19)
    assert real_episode(saved, VIDEOS, 2, None, '3') == (2, 3)
    ids.save(page, DUNE[1])
    assert real_episode(ids.get(page), VIDEOS, 102, 'Part 2', '3') is None
    (tmp_path / 'ids.json').write_text('{"topcinema:/series/x": {"imdb": "../../x"}}')
    assert ids.get(page) is None


def test_episode_codes():
    assert [parse_episode_code(text) for text in ('S04E17', '4x17', 's4 e17', '4 17')] == [(4, 17)] * 4
    for text in ('', 'S04', 'E17', 'abc', 'S01E00'):
        with pytest.raises(ValueError):
            parse_episode_code(text)


def test_answers_are_kept_for_a_day_and_survive_an_outage(tmp_path):
    with patch.object(public_data, 'fetch', return_value=b'{"a": 1}') as fetch:
        assert public_data.cached_json('https://x.test/a', tmp_path) == {'a': 1}
        assert public_data.cached_json('https://x.test/a', tmp_path) == {'a': 1}
        assert fetch.call_count == 1
        fetch.side_effect = ConnectionError
        assert public_data.cached_json('https://x.test/a', tmp_path, max_age=-1) == {'a': 1}
        with pytest.raises(ConnectionError):
            public_data.cached_json('https://x.test/b', tmp_path)
    (tmp_path / 'keep.txt').write_text('mine')
    public_data.remove_old(tmp_path, keep=-1)
    assert [path.name for path in tmp_path.iterdir()] == ['keep.txt']


def test_only_secure_answers_of_a_sensible_size_are_read():
    class Answer:
        status_code, closed = 200, False

        def iter_content(self):
            return iter([b'x' * 10] * 10)

        def close(self):
            self.closed = True
    answer = Answer()
    with patch.object(public_data.requests, 'get', return_value=answer) as get:
        body = public_data.fetch('https://x.test/', 100)
        assert isinstance(body, bytes) and body == b'x' * 100
        assert answer.closed
        answer.closed = False
        with pytest.raises(ValueError):
            public_data.fetch('https://x.test/', 99)
        assert answer.closed
        get.reset_mock()
        with pytest.raises(ValueError):
            public_data.fetch('http://x.test/', 100)
        get.assert_not_called()
