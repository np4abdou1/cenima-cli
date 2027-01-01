"""Real Windows ConPTY checks; run with a Python that has optional pywinpty.

Example: python tools/windows_terminal_smoke.py --python C:/Python314/python.exe
The application interpreter needs the project dependencies, not pywinpty.
Scenarios cover prompt input, fzf and built-in menus, batch selection, saved
selection, retry shortcuts, live download refresh, and a fixture search flow.
All state is temporary and there are no provider requests or real transfers.
"""
import asyncio
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
APP_SCENARIOS = ('flow', 'direct', 'settings', 'welcome', 'guide', 'setup')


def child(mode):
    sys.path.insert(0, str(ROOT))
    import cenima.cli as cli
    from cenima.history import HistoryManager

    cli.configure_utf8_terminal()
    if mode == 'prompt':
        value = cli.CustomPrompt(cli.CONSOLE, cli.THEMES['blue']).ask('Input')
        print('PROMPT_RESULT=' + json.dumps(value), flush=True)
        time.sleep(0.5)
        return
    if mode in ('fzf', 'fallback', 'fzf_initial', 'fzf_retry', 'multi'):
        app = object.__new__(cli.CinemaCLI)
        app.config = type('Config', (), {'get_theme': lambda self: cli.THEMES['blue']})()
        options = {'initial_index': 1} if mode == 'fzf_initial' else {'shortcuts': {'r': 1}} if mode == 'fzf_retry' else {'multi': True} if mode == 'multi' else {}
        with patch('cenima.cli.shutil.which', return_value=None) if mode in ('fallback', 'multi') else ExitStack():
            result = app.run_fzf(['First 🎬 عربي', 'Second français'], title='SMOKE_MENU', details=['FACT_LINE'], **options)
        print('MENU_RESULT=' + str(result), flush=True)
        time.sleep(0.5)
        return
    if mode in ('letters_typing', 'letters_key'):
        app = object.__new__(cli.CinemaCLI)
        app.config = type('Config', (), {'get_theme': lambda self: cli.THEMES['blue']})()
        result = app.run_fzf(['Office', 'House of cards', 'Dark'], title='SMOKE_MENU', shortcuts={'o': 'options'})
        print('MENU_RESULT=' + str(getattr(result, 'action', result)), flush=True)
        time.sleep(0.5)
        return
    if mode == 'downloads':
        app = object.__new__(cli.CinemaCLI)
        app.config = type('Config', (), {'get_theme': lambda self: cli.THEMES['blue']})()
        started = time.monotonic()

        class Store:
            def jobs(self):
                percentage = '10%' if time.monotonic() - started < 2 else '75%'
                return [{'id': str(i), 'download_title': 'A long episode title ' * 5 + str(i),
                         'status': 'running', 'error': '', 'progress': percentage}
                        for i in range(20)]

        app._media_store = Store()
        app.show_live_downloads()
        print('DOWNLOADS_EXITED', flush=True)
        time.sleep(0.5)
        return

    if mode == 'library':
        from cenima.library import MediaStore
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            app = object.__new__(cli.CinemaCLI)
            app.config = type('Config', (), {'get_theme': lambda self: cli.THEMES['blue']})()
            app._media_store = MediaStore(folder / 'media.sqlite3')
            for number in (1, 2):
                title = f'Fixture S01E0{number}'
                app.media_store.enqueue({
                    'catalog_url': f'https://fixture.test/{number}', 'show_url': 'https://fixture.test/show',
                    'show_title': 'Fixture', 'download_title': title, 'content_type': 'series',
                    'season_number': 1, 'episode_number': str(number)}, folder)
                path = folder / (title + '.mp4')
                path.write_bytes(b'media')
                app.media_store.complete(app.media_store.next_pending(), path)
            asyncio.run(app.show_library())
        print('LIBRARY_EXITED', flush=True)
        time.sleep(0.5)
        return

    class FixtureCatalogue:
        base_url = 'https://fixture.test'

        def check_address(self):
            return self.base_url

        def provider(self, identity):
            from cenima.providers import provider_class
            return provider_class(identity)()

        def search_page(self, query, page=1, quick=False):
            return {'results': self.search(query), 'more': False}

        def search(self, query):
            return [
                {'title': 'Hijack عربي', 'type': 'series', 'url': 'https://fixture.test/one', 'metadata': {}},
                {'title': 'Hijack français', 'type': 'movie', 'url': 'https://fixture.test/two', 'metadata': {}},
                {'title': 'Hijack English', 'type': 'series', 'url': 'https://fixture.test/three', 'metadata': {}},
            ]

    with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
        directory = Path(directory)
        stack.enter_context(patch.object(cli, 'CONFIG_DIR', directory))
        stack.enter_context(patch.object(cli, 'CONFIG_FILE', directory / 'config.json'))
        stack.enter_context(patch.object(cli, 'HistoryManager', lambda: HistoryManager(directory / 'history.json')))
        stack.enter_context(patch.object(cli, 'get_github_stars', return_value=0))
        stack.enter_context(patch('cenima.updates.UpdateChecker.check', return_value=False))
        stack.enter_context(patch.object(cli, 'scraper', FixtureCatalogue()))
        if mode != 'setup':
            (directory / 'config.json').write_text('{}', encoding='utf-8')
        try:
            cli.main(['hijack'] if mode == 'direct' else [])
        except SystemExit as stopped:
            if stopped.code not in (0, None):
                raise
        print('SAVED_QUALITY=' + cli.Config().stream_quality, flush=True)
        print('FLOW_EXITED', flush=True)
        time.sleep(0.5)


def exercise(python, mode, steps):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as state:
        return _exercise(python, mode, steps, state)


def _exercise(python, mode, steps, state):
    import winpty

    columns, rows = (70, 12) if mode == 'downloads' else (35, 10) if mode == 'welcome' else (110, 35)
    terminal = winpty.PTY(columns, rows, backend=winpty.Backend.ConPTY)
    arguments = subprocess.list2cmdline([str(Path(__file__).resolve()), '--child', mode])
    environment = {key: value for key, value in os.environ.items() if key != 'TERM'}
    # Never read or write the developer's own settings, searches or queue.
    environment['CENIMA_CONFIG_DIR'] = state
    with patch.dict(os.environ, environment, clear=True):
        terminal.spawn(python, arguments, cwd=str(ROOT))
    output = ''
    transcript = ''
    win32_input = False
    pending = list(steps)
    left_page = False
    started = time.monotonic()
    deadline = started + 30
    try:
        while time.monotonic() < deadline:
            chunk = terminal.read(False)
            if chunk:
                output = (output + chunk)[-20000:]
                transcript = (transcript + chunk)[-40000:]
                left_page = left_page or '\x1b[?1049l' in transcript
                win32_input = win32_input or '\x1b[?9001h' in transcript
            plain = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', output)
            if pending and pending[0][0] in plain:
                marker, keys = pending.pop(0)
                if left_page and mode in APP_SCENARIOS and marker not in ('FLOW_EXITED', 'SAVED_QUALITY=720p'):
                    raise RuntimeError('The full-screen page was closed before the app ended')
                output = ''
                if keys is None:
                    continue
                elif keys:
                    time.sleep(0.2)
                    # Separate key events so startup rendering cannot consume
                    # the following Enter before the child is ready.
                    tokens = re.findall(r'\x1b\[[A-D]|.', keys, flags=re.DOTALL)
                    for token in tokens:
                        if win32_input:
                            # ConPTY requests Win32 input records. These are
                            # needed when a child enables VT console input.
                            special = {'\x1b[A': (38, 72, 0), '\x1b[B': (40, 80, 0),
                                       '\r': (13, 28, 13), '\b': (8, 14, 8), '\x1b': (27, 1, 27)}
                            control = 0
                            if token in special:
                                vk, scan, char, control = (*special[token], 0)
                            else:
                                vk = ord(token.upper()) if len(token.upper()) == 1 else 0
                                scan, char = 0, ord(token)
                            terminal.write(f'\x1b[{vk};{scan};{char};1;{control};1_')
                            terminal.write(f'\x1b[{vk};{scan};{char};0;{control};1_')
                        else:
                            terminal.write(token)
                        time.sleep(0.03)
                else:
                    return {'scenario': mode, 'passed': True,
                            'seconds': round(time.monotonic() - started, 2)}
            if not terminal.isalive():
                break
            if not chunk:
                time.sleep(0.005)
        raise RuntimeError('Unreached step: ' + repr(pending[0] if pending else None) + '\n' + repr(transcript[-3000:]))
    finally:
        if terminal.isalive():
            terminal.write('\x03')
            time.sleep(0.15)
        if terminal.isalive():
            subprocess.run(['taskkill', '/PID', str(terminal.pid), '/T', '/F'], capture_output=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--python', default=sys.executable)
    parser.add_argument('--only', help='Run one scenario')
    parser.add_argument('--child', choices=['prompt', 'fzf', 'fallback', 'fzf_initial', 'fzf_retry', 'letters_typing', 'letters_key', 'multi', 'downloads', 'library', 'flow', 'direct', 'welcome', 'settings', 'guide', 'setup'])
    args = parser.parse_args()
    if args.child:
        child(args.child)
        return
    if os.name != 'nt':
        parser.error('ConPTY checks require Windows')
    scenarios = {
        'prompt': [('Input', 'caféع\b\r'), ('PROMPT_RESULT="caf\\u00e9"', '')],
        'fzf': [('FACT_LINE', 'Second\r'), ('MENU_RESULT=1', '')],
        'fallback': [('FACT_LINE', '\x1b[B\r'), ('MENU_RESULT=1', '')],
        'fzf_initial': [('Second', '\r'), ('MENU_RESULT=1', '')],
        'fzf_retry': [('Second', 'r'), ('MENU_RESULT=1', '')],
        'letters_typing': [('Dark', 'house\r'), ('MENU_RESULT=1', '')],
        'letters_key': [('Dark', 'o'), ('MENU_RESULT=options', '')],
        'multi': [('Second', '\t\x1b[B\t\r'), ('MENU_RESULT=[0, 1]', '')],
        'downloads': [('10.0%', None), ('75.0%', '\x1b'), ('DOWNLOADS_EXITED', '')],
        'library': [('2/2', '\r'), ('episodes ready', 'o'), ('disk', '\x1b'),
                    ('episodes ready', '\x1b'), ('ready to play', '\x1b'), ('LIBRARY_EXITED', '')],
        'flow': [('Search', 'hija\r'), ('Hijack', '\x1b'), ('Search', 'exit\r')],
        'direct': [('Hijack', '\x1b'), ('Search', 'exit\r'), ('FLOW_EXITED', '')],
        'settings': [('Search', '/settings\r'), ('Appearance', '\x1b[B\r'), ('Preferred', '\r'), ('240p', '\x1b[B\x1b[B\r'),
                     ('Preferred', '\x1b'), ('Appearance', '\x1b'), ('Search', 'exit\r'), ('SAVED_QUALITY=720p', '')],
        'guide': [('Search', '/menu\r'), ('Lists of the provider', '\x1b'), ('Search', '/help\r'), ('run a command', '\x1b'),
                  ('Search', '/doctor\r'), ('Log file', '\x1b'), ('Search', '/browse\r'), ('Netflix', '\x1b'),
                  ('Search', '/provider\r'), ('My videos', '\x1b'), ('Search', '/archive\r'), ('Not now', '\r'), ('Only what the video has', '\x1b'),
                  ('Film noir', '\x1b'), ('Search Internet Archive', '/last-mv\r'), ('has no list', '\x1b'), ('Search Internet Archive', '/decades\r'), ('Films of the 1950s', '\x1b'),
                  ('Search', 'exit\r'), ('FLOW_EXITED', '')],
        'setup': [('A few quick steps', '\r'), ('come from', '\r'), ('prefer', '720p\r'), ('downloads go', '\r'), ('ready', '\r'),
                  ('Search', 'exit\r'), ('SAVED_QUALITY=720p', '')],
        'welcome': [('Search', 'x' * 45), ('xxxxx', '\x1bexit\r'), ('FLOW_EXITED', '')],
    }
    for mode, steps in scenarios.items():
        if args.only and mode != args.only:
            continue
        if mode == 'flow':
            # The application exits via SystemExit, so use a visible goodbye
            # marker as the final assertion rather than a fixture return value.
            steps.append(('FLOW_EXITED', ''))
        print(json.dumps(exercise(args.python, mode, steps)), flush=True)


if __name__ == '__main__':
    main()
