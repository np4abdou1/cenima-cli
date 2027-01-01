"""Check on the live site that the app can still search, open titles and find a video.

Run from the checkout: python tools/site_check.py
It opens a few pages like a user would. No video is downloaded and no address is printed.
"""
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cenima.processor import ServerProcessor
from cenima.scraper import TopCinemaScraper

ATTEMPTS = 3


def attempt(name, action):
    """Run one step, repeating it so that a short network problem is not reported."""
    reason = ''
    for number in range(ATTEMPTS):
        if number:
            time.sleep(5)
        try:
            result = action()
        except Exception as exc:
            reason = type(exc).__name__
            continue
        if result:
            print(f'ok      {name}', flush=True)
            return result
        reason = 'nothing found'
    raise SystemExit(f'FAILED  {name}: {reason}')


def playable(scraper, servers):
    for server in servers:
        if server.get('video_url') or ServerProcessor().extract(server.get('embed_url'), scraper.base_url):
            return True
    return False


def main():
    scraper = attempt('Open the site', TopCinemaScraper)

    def find(query, kinds):
        def search():
            matches = [item for item in scraper.search(query)
                       if query.casefold() in item['title'].casefold() and item['type'] in kinds]
            return matches[:1]
        return attempt(f'Search for {query}', search)[0]

    series = find('Suits', ('series', 'anime'))
    seasons = attempt('Open a series', lambda: (scraper.get_show_details(series['url']) or {}).get('seasons'))
    episodes = attempt('List its episodes', lambda: scraper.fetch_season_episodes(seasons[0]))
    servers = attempt('List the servers of an episode', lambda: scraper.fetch_episode_servers(episodes[0]))
    attempt('Find a video for an episode', lambda: playable(scraper, servers))

    movie = find('Dune', ('movie',))
    servers = attempt('Open a movie and list its servers', lambda: (
        scraper.get_show_details(movie['url']) or {}).get('servers'))
    attempt('Find a video for a movie', lambda: playable(scraper, servers))
    print('The site works with the app.')


if __name__ == '__main__':
    main()
