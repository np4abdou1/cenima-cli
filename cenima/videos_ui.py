"""The user's own folders and the videos in them."""
import os

from rich.markup import escape

from .models import NavigationOutcome
from .providers import provider_of
from .providers.folders import Folders, folder_list

MANAGE = {'manage': True}


class VideoScreens:
    """Mixed into CinemaCLI."""

    async def show_videos(self):
        index, age = 0, 0
        while True:
            # A list, because "no videos" is not a failure to retry.
            found = await self._load_with_retry('Looking through your folders', lambda: [Folders.titles(age)])
            if not found:
                return
            titles, age = found[0], 300
            entries = titles + [MANAGE]
            selected = self.run_fzf_objects(
                entries, lambda item: '[dim]Folders…[/]' if item is MANAGE else self._result_label(item),
                prompt='Select ❯ ', title='My videos', initial_index=min(index, len(entries) - 1),
                subtitle=self._count(titles) if titles else 'No videos were found in your folders',
                header='Enter: open · Esc: back')
            if selected is None:
                return
            index = entries.index(selected)
            if selected is MANAGE:
                self.manage_folders()
                age = 0
            elif await self.show_details_flow(selected) == NavigationOutcome.SEARCH:
                return

    @staticmethod
    def _count(titles):
        return f"{len(titles)} {'title' if len(titles) == 1 else 'titles'}"

    def folder_summary(self):
        count = len(folder_list.all())
        return f"{count} {'folder' if count == 1 else 'folders'}" if count else 'None'

    def manage_folders(self):
        """Add or remove folders. The files in them are never changed."""
        index = 0
        while True:
            folders = folder_list.all()
            rows = [escape(item['path']) + '[dim]' + (' · Arabic text in the picture' if item['arabic'] else '')
                    + ('' if os.path.isdir(item['path']) else ' · not connected') + '[/]' for item in folders]
            choice = self.run_fzf(rows + ['Add a folder', 'Back'], title='My video folders', initial_index=index,
                                  details=self._wrapped('Films and series you already have, on this computer or on a disk. '
                                                        'The app only reads them: it never moves, renames or deletes them.'))
            if choice is None or choice > len(folders):
                return
            index = choice
            try:
                if choice == len(folders):
                    path = self.ask_text('Folder, for example D:\\Movies')
                    if path:
                        folder_list.add(path)
                else:
                    self._edit_folder(folders[choice])
            except (OSError, ValueError) as exc:
                self.run_fzf(['Back'], title='This folder cannot be used', subtitle=escape(str(exc)))

    def _edit_folder(self, folder):
        choice = self.run_fzf(
            [f"Arabic text in the picture · {'Yes' if folder['arabic'] else 'No'}",
             'Remove from the app (your files stay)', 'Back'],
            title=escape(folder['path']), subtitle='Say Yes if Arabic is part of the picture in these videos. '
                                                   'Other subtitles are then shown above it')
        if choice == 0:
            folder_list.mark(folder['path'], not folder['arabic'])
        elif choice == 1:
            folder_list.remove(folder['path'])

    def _is_own(self, url=None):
        """Whether a title, by default the open one, is a file of the user."""
        return provider_of(url or getattr(self, 'current_show_url', None)).local

    def show_page(self, url):
        """The title's page in the browser, or the file in its folder."""
        if not self._is_own(url):
            return self.open_in_browser(url)
        from .storage import show_in_folder
        files = Folders.files(url)
        if files:
            show_in_folder(files[0])
        else:
            self.run_fzf(['Back'], title='This video is not in your folders now')
