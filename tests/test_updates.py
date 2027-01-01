"""Finding out about a newer version, and saying so without getting in the way."""
import asyncio
import json
import time
from unittest.mock import Mock, patch

import pytest

import cenima.cli as cli_module
from cenima.updates import UpdateChecker, update_command, version_numbers
from test_guide import answer, app  # noqa: F401  (app is a fixture)

background_check = UpdateChecker.check_in_background  # Before conftest replaces it.


def checker(tmp_path, latest='v0.3.0', current='0.2.1'):
    fetch = Mock(side_effect=latest) if isinstance(latest, Exception) else Mock(return_value=latest)
    return UpdateChecker(tmp_path / 'update.json', fetch, current)


@pytest.mark.parametrize('latest, expected', [
    ('v0.2.1', ''), ('v0.2.0', ''), ('v0.2.2', '0.2.2'), ('0.10.0', '0.10.0'), ('v1', '1'), ('v0.2.1.0', '')])
def test_only_a_newer_version_counts(tmp_path, latest, expected):
    updates = checker(tmp_path, latest)
    assert updates.check() and updates.available == expected


@pytest.mark.parametrize('latest', ['nightly', 'v1.0-beta', '', None, OSError('offline')])
def test_unusable_answers_change_nothing(tmp_path, latest):
    updates = checker(tmp_path, latest)
    assert not updates.check() and updates.available == '' and not updates.path.exists()


def test_the_answer_is_remembered_and_forgotten_after_updating(tmp_path):
    checker(tmp_path).check()
    assert checker(tmp_path).available == '0.3.0'
    assert checker(tmp_path, current='0.3.0').available == ''


@pytest.mark.parametrize('saved', ['[]', '{', '{"latest": "v9"}', '{"latest": 5, "checked": "x"}'])
def test_a_damaged_file_is_ignored(tmp_path, saved):
    (tmp_path / 'update.json').write_text(saved, encoding='utf-8')
    assert checker(tmp_path).available == ''


def test_github_is_not_asked_again_too_soon(tmp_path):
    path = tmp_path / 'update.json'
    for age, calls in ((60, 0), (13 * 3600, 1), (-86400, 1)):
        path.write_text(json.dumps({'latest': 'v0.2.1', 'checked': time.time() - age}), encoding='utf-8')
        updates = checker(tmp_path)
        background_check(updates)
        if updates._thread:
            updates._thread.join(5)
        assert updates.fetch.call_count == calls


def home_text(app):
    app.goodbye, app.check_site_address = Mock(), Mock()
    prompt = Mock()
    prompt.ask.side_effect = ['exit']
    with patch.object(cli_module, 'CustomPrompt', return_value=prompt), \
            patch.object(cli_module.CONSOLE, 'print') as printed, pytest.raises(SystemExit):
        asyncio.run(app.search_flow())
    return ' '.join(str(call.args[0]) for call in printed.call_args_list if call.args)


def test_home_and_errors_mention_a_new_version_only_when_wanted(app, tmp_path):
    app._updates = checker(tmp_path)
    app._updates.check()
    assert 'Version 0.3.0 is available' in home_text(app)
    screens = answer(app, 'Back')
    asyncio.run(app._load_with_retry('Loading', Mock(side_effect=OSError('down'))))
    assert any('0.3.0' in line for line in screens[0].details)
    app.config.check_updates = False
    assert 'is available' not in home_text(app)


def test_update_screen_shows_the_command(app, tmp_path):
    app._updates = checker(tmp_path)
    app.open_in_browser = Mock()
    screens = answer(app, 'See what changed', 'Back')
    assert asyncio.run(app.handle_command('/update'))
    assert '0.3.0' in screens[0].title and any(update_command() in line for line in screens[0].details)
    app.open_in_browser.assert_called_once()


@pytest.mark.parametrize('latest, title', [('v0.2.1', 'You have the latest version'), (OSError(), 'GitHub did not answer')])
def test_update_screen_without_a_new_version(app, tmp_path, latest, title):
    app._updates = checker(tmp_path, latest)
    screens = answer(app, 'Back')
    app.show_update()
    assert screens[0].title == title


def test_version_numbers():
    assert version_numbers('v0.2.1') < version_numbers('0.2.10') < version_numbers('1')
