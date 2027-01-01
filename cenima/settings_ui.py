"""The /settings screens. Every row shows its current value and is saved at once."""
import json
from pathlib import Path

from rich.markup import escape

from .preferences import PREFERENCES, SERVERS, SPEEDS, check, default, parse_mpv_options
from .streams import QUALITIES
from .subtitles import MAIN, NAMES as LANGUAGE_NAMES

LANGUAGES = {**{code: LANGUAGE_NAMES[code] for code in MAIN}, '': 'No preference'}
NAMES = {
    'stream_quality': {'best': 'Best available'},
    'download_quality': {'best': 'Best available'},
    'preferred_server': {'auto': 'Automatic'},
    'download_speed': {'unlimited': 'Unlimited', '10MB/s': '10 MB/s', '5MB/s': '5 MB/s', '2MB/s': '2 MB/s'},
    'download_subtitles': {'ask': 'Ask each time', 'mine': 'My subtitle languages', 'no': 'None'},
    'buffering': {'normal': 'Normal', 'large': 'Large (for slow connections)'},
    'subtitle_language': LANGUAGES,
    'subtitle_second_language': {**LANGUAGES, '': 'None'},
    'subtitle_size': {'small': 'Small', 'normal': 'Normal', 'large': 'Large'},
    'download_concurrency': {1: '1 (recommended)'},
    'volume': {100: '100% (player default)'},
}


class SettingsScreens:
    """Mixed into CinemaCLI, which provides the picker, the configuration and the stores."""

    def setting_text(self, key):
        value = getattr(self.config, key)
        if isinstance(value, bool):
            return 'On' if value else 'Off'
        named = NAMES.get(key, {}).get(value)
        return named or (f'{value}%' if key == 'volume' else str(value) or 'Not set')

    def save_setting(self, key, value):
        from .settings_io import apply_settings
        apply_settings(self.config, {key: check(key, value)})
        self._sync_worker_preferences()

    def _toggle(self, label, key):
        return label, self.setting_text(key), lambda: self.save_setting(key, not getattr(self.config, key))

    def _choice(self, label, key, values, hint=None):
        def choose():
            current = getattr(self.config, key)
            names = [NAMES.get(key, {}).get(value, f'{value}%' if key == 'volume' else str(value)) for value in values]
            picked = self.run_fzf([name + ('  ✓' if value == current else '') for name, value in zip(names, values)],
                                  title=label, subtitle=hint,
                                  initial_index=values.index(current) if current in values else 0)
            if picked is not None:
                self.save_setting(key, values[picked])
        return label, self.setting_text(key), choose

    def show_settings(self):
        sections = [
            ('Provider', self._provider_rows, 'Searches, lists, streams and downloads use only this one'),
            ('Streaming', self._streaming_rows, None),
            ('Player', self._player_rows, 'Used the next time a video opens'),
            ('Subtitles', self._subtitle_rows, 'Used with the providers whose videos have no text in the picture'),
            ('Downloads', self._download_rows, 'Quality and speed apply to downloads you add from now on'),
            ('Appearance', self._appearance_rows, None),
            ('General', self._general_rows, None),
            ('Privacy', self._privacy_rows, None),
            ('Backup', self._backup_rows, None),
        ]
        index = 0
        while True:
            labels = [f"{name.ljust(16)} [dim]{escape(summary)}[/]"
                      for (name, _, _), summary in zip(sections, self._section_summaries())]
            choice = self.run_fzf(labels + ['Back'], title='Settings', initial_index=index,
                                  subtitle='Changes are saved immediately')
            if choice is None or choice >= len(sections):
                return
            index = choice
            self._settings_section(*sections[choice])

    def _section_summaries(self):
        config, text = self.config, self.setting_text

        def either(key, on, off):
            return on if getattr(config, key) else off
        server = 'any server' if config.preferred_server == 'auto' else config.preferred_server + ' first'
        return [
            self.source.name,
            f"{text('stream_quality')} · {server}" + either('autoplay_next', ' · autoplay', ''),
            f"{either('fullscreen', 'Full screen', 'Window')} · volume {config.volume}%",
            f'Not used with {self.source.name}' if not self.source.extra_subtitles else either('subtitles', f"{text('subtitle_language')} · {text('subtitle_size').lower()} text", 'Hidden'),
            f"{text('download_quality')} · {config.download_dir}",
            f"{config.theme.title()} theme",
            either('notifications', 'Notifications on', 'Notifications off'),
            f"History {either('remember_history', 'on', 'off')} · searches {either('remember_searches', 'on', 'off')}",
            'Export, import, reset',
        ]

    def _settings_section(self, name, rows, hint):
        index = 0
        while True:
            entries = rows()
            width = max(len(label) for label, _, _ in entries) + 3
            choice = self.run_fzf(
                [f"{label.ljust(width)}[bold]{escape(str(value or ''))}[/]" for label, value, _ in entries] + ['Back'],
                title=name, subtitle=hint, header='Enter: change · Esc: back', initial_index=index)
            if choice is None or choice >= len(entries):
                return
            index = choice
            try:
                entries[choice][2]()
            except (OSError, ValueError, RuntimeError) as exc:
                self.run_fzf(['Back'], title=f'{entries[choice][0]} could not be changed', subtitle=escape(str(exc)))

    def _provider_rows(self):
        from . import cli
        rows = [('Provider', self.source.name, self.choose_provider)]
        if 'address' in self.source.features:
            rows.append(('Site address', cli.scraper.base_url or 'Automatic', self._change_site_address))
        if self.source.local:
            rows.append(('My video folders', self.folder_summary(), self.manage_folders))
        if self.source.extra_subtitles:
            rows.append(('Subtitles', self._section_summaries()[3],
                         lambda: self._settings_section('Subtitles', self._subtitle_rows, None)))
        return rows

    def _streaming_rows(self):
        return [
            self._choice('Quality', 'stream_quality', list(QUALITIES),
                         'If a title does not have it, the nearest lower quality is played'),
            self._toggle('Ask for the quality every time', 'ask_stream_quality'),
            self._choice('Preferred server', 'preferred_server', list(SERVERS),
                         'Used first when several servers offer the quality you want'),
            self._toggle('Change server automatically', 'auto_server'),
            self._toggle('Play the next episode automatically', 'autoplay_next'),
            self._toggle('Skip intros', 'skip_intro'),
            *([self._toggle('Find intros of anime online', 'anime_intros')] if self.source.anime else []),
        ]

    def _player_rows(self):
        options = self.config.mpv_args
        return [
            self._toggle('Start in full screen', 'fullscreen'),
            self._toggle('Hardware decoding', 'hwdec'),
            self._choice('Buffering', 'buffering', ['normal', 'large'],
                         'Large loads up to 5 minutes ahead and uses more memory'),
            self._choice('Starting volume', 'volume', [100, 90, 80, 70, 60, 50, 40, 30, 20, 10]),
            ('Extra mpv options', ' '.join(options) or 'None', self._edit_mpv_options),
        ]

    def _edit_mpv_options(self):
        while True:
            options = list(self.config.mpv_args)
            choice = self.run_fzf(['Add options'] + [f'Remove {escape(option)}' for option in options] + ['Back'],
                                  title='Extra mpv options', subtitle='For advanced use, for example --speed=1.25')
            if choice == 0:
                text = self.ask_text('mpv options')
                if text:
                    self.save_setting('mpv_args', options + parse_mpv_options(text))
            elif choice is None or choice > len(options):
                return
            else:
                self.save_setting('mpv_args', options[:choice - 1] + options[choice:])

    def _subtitle_rows(self):
        return [
            self._toggle('Show subtitles', 'subtitles'),
            self._choice('Language', 'subtitle_language', list(LANGUAGES)),
            self._choice('Second choice', 'subtitle_second_language', list(LANGUAGES), 'Used when the first language has no subtitles'),
            self._toggle('Find subtitles online', 'online_subtitles'),
            self._choice('Text size', 'subtitle_size', ['small', 'normal', 'large']),
        ]

    def _download_rows(self):
        return [
            self._choice('Quality', 'download_quality', list(QUALITIES),
                         'If a title does not have it, the nearest lower quality is downloaded'),
            self._toggle('Ask for the quality every time', 'ask_download_quality'),
            *([self._choice('Subtitles', 'download_subtitles', ['ask', 'mine', 'no'],
                            'Saved beside the video · needs Find subtitles online, under Subtitles')]
              if self.source.extra_subtitles else []),
            self._choice('Speed limit', 'download_speed', list(SPEEDS), 'Applies to each download separately'),
            self._choice('Downloads at the same time', 'download_concurrency', [1, 2, 3],
                         'Higher values share your connection and use more CPU and disk'),
            self._toggle('Delete leftover parts when finished', 'clean_partials'),
            ('Change media folder', self.config.download_dir, self._change_media_folder),
            ('Open media folder', '', self._open_media_folder),
        ]

    def _change_media_folder(self):
        from . import cli
        value = self.ask_text(f'New media folder (now {self.config.download_dir})')
        if not value:
            return
        with cli.CONSOLE.status('Moving completed media…'):
            result = self.set_download_folder(value)
        self.run_fzf(['Back'], title='Media folder saved', subtitle=escape(
            f"{result['moved']} moved · {result['deduplicated']} identical copies merged · {result['folder']}"))

    def _open_media_folder(self):
        from .storage import open_media_folder
        open_media_folder(Path(self.config.download_dir).expanduser().resolve())

    def _appearance_rows(self):
        return [
            ('Theme', self.config.theme.title(), self.theme_selector),
            self._toggle('Animations', 'animations'),
            ('Your name', self.config.user_name or 'Not set', self._change_name),
        ]

    def _change_name(self):
        if self.config.user_name:
            choice = self.run_fzf(['Change', 'Remove', 'Back'], title=escape(self.config.user_name))
            if choice == 1:
                self.save_setting('user_name', '')
            if choice != 0:
                return
        value = self.ask_text('Your name')
        if value:
            self.save_setting('user_name', value)

    def _general_rows(self):
        return [
            self._toggle('Notify when downloads finish', 'notifications'),
            self._toggle('Tell me about new versions', 'check_updates'),
            ('Check for problems', '', self.show_doctor),
        ]

    def _change_site_address(self):
        from . import cli
        choice = self.run_fzf(['Find the working address', 'Enter an address', 'Back'], title='Site address',
                              subtitle='The app follows the site when it moves; this is only needed if that fails')
        if choice not in (0, 1):
            return
        address = None
        if choice == 1:
            address = self.ask_text('Site address')
            if not address:
                return
            from .validation import validate_http_url
            address = validate_http_url(address if '://' in address else 'https://' + address).rstrip('/')
        with cli.CONSOLE.status('Checking the site…'):
            found = cli.scraper.check_address(address)
        if found:
            self.run_fzf(['Back'], title='The site is working', subtitle=escape(found))
        else:
            raise ValueError('That address did not show the site. The previous one is kept.' if address else
                             'No known address is answering. Check your connection and try again.')

    def _privacy_rows(self):
        from .search import RecentSearches
        history, searches = len(self.history.get_recent_history(limit=100000)), len(RecentSearches().load())
        return [
            self._toggle('Remember what I watch', 'remember_history'),
            self._toggle('Remember my searches', 'remember_searches'),
            ('Clear watch history', f'{history} entries', self.confirm_clear_history),
            ('Clear recent searches', f'{searches} searches', self._clear_searches),
            ('Clear subtitle choices', '', self._clear_subtitles),
        ]

    def confirm_clear_history(self):
        if self.run_fzf(['Keep', 'Clear everything'], title='Clear all watch history?',
                        subtitle='Saved positions and watched marks are lost. This cannot be undone.') == 1:
            self.history.clear_history()
            self.next_up.keep_only([])

    def _clear_searches(self):
        from .search import RecentSearches
        RecentSearches().clear()
        self.search_history = []

    def _clear_subtitles(self):
        if self.run_fzf(['Keep', 'Clear'], title='Clear subtitle choices and downloaded subtitles?',
                        subtitle='Also forgets which title each page was matched with') != 1:
            return
        from .public_data import remove_old
        for store in (self.subtitle_choices, self.title_ids):
            store.path.unlink(missing_ok=True)
        remove_old(self.subtitle_folder, keep=-1)

    def _backup_rows(self):
        return [
            ('Export settings to a file', '', self.export_settings),
            ('Import settings from a file', '', self.import_settings),
            ('Reset to defaults', '', self._reset_settings),
        ]

    def export_settings(self):
        from .settings_io import write_settings_export
        usual = Path.home() / 'cenima-settings.json'
        choice = self.run_fzf([f'Save as {escape(str(usual))}', 'Choose another file', 'Back'], title='Export settings')
        path = usual if choice == 0 else self.ask_text('Save settings as') if choice == 1 else None
        if not path:
            return
        path = Path(path).expanduser()
        if path.exists() and self.run_fzf(['Keep it', 'Replace it'], title='This file already exists',
                                          subtitle=escape(str(path))) != 1:
            return
        write_settings_export(self.config, path)
        self.run_fzf(['Back'], title='Settings exported', subtitle=escape(str(path)))

    def import_settings(self):
        from .settings_io import apply_settings, read_settings_import
        path = self.ask_text('Settings file to import')
        if not path:
            return
        try:
            apply_settings(self.config, read_settings_import(path))
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.run_fzf(['Back'], title='Nothing was imported', subtitle=escape(str(exc)))
            return
        self._sync_worker_preferences()
        self.run_fzf(['Back'], title='Settings imported', subtitle='Extra mpv options are never imported')

    def _reset_settings(self):
        if self.run_fzf(['Keep my settings', 'Reset'], title='Reset all settings to their defaults?',
                        subtitle='Your media folder, library, history and downloads are kept') != 1:
            return
        from .settings_io import apply_settings
        apply_settings(self.config, {key: default(key) for key in PREFERENCES if key != 'download_dir'})
        self._sync_worker_preferences()

    def ask_text(self, label):
        """One line of text, or None when the user presses Esc."""
        from . import cli
        cli.CONSOLE.clear()
        cli.CONSOLE.print('[dim]Enter: confirm · Esc: cancel[/dim]')
        value = cli.CustomPrompt(cli.CONSOLE, self.theme).ask(f'{escape(label)} ❯')
        value = value.strip().strip('"') if value and value != '/exit' else ''
        return value or None
