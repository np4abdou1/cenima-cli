"""Drawing and picking from lists, with fzf or the built-in picker, and loading with a retry."""
import asyncio
import logging
import re
import shutil
import subprocess
import textwrap
from contextlib import nullcontext
from typing import Any, Dict, List, Optional

from rich.cells import cell_len
from rich.console import Console
from rich.markup import MarkupError, escape
from rich.text import Text

from .details import fact_lines
from .errors import explain
from .picker import PickerAction

logger = logging.getLogger(__name__)


class ListScreens:
    """Mixed into CinemaCLI."""

    @staticmethod
    def _keep_screen():
        """Stay on the app's own full-screen page.

        Another program may leave it when it ends, and everything drawn after
        that would pile up in the terminal's scrollback.
        """
        if cli.CONSOLE.is_alt_screen:
            cli.CONSOLE.set_alt_screen(True)

    @staticmethod
    def _wrapped(text):
        return [escape(line) for line in textwrap.wrap(str(text), width=max(20, cli.CONSOLE.width - 8))]

    def _title_facts(self):
        return fact_lines(getattr(self, 'current_details', None), cli.CONSOLE.height >= 30)

    def _color(self, name):
        return self.theme.get(name, 'cyan') if getattr(self, 'config', None) else 'cyan'

    @staticmethod
    def _roomy():
        """Blank lines are only worth it when the list still has space."""
        return cli.CONSOLE.height >= 24

    def _key_lines(self, hints):
        """'Enter: play' style hints side by side, continued on a new line instead of being cut."""
        lines, used, room = [], 0, max(20, cli.CONSOLE.width - 12)
        for hint in hints:
            key, _, action = hint.partition(': ')
            size = cell_len(f'{key} {action}') + 4
            if not lines or used + size > room:
                lines.append('')
                used = 0
            lines[-1] += ('    ' if lines[-1] else '') + f"[bold {self._color('secondary')}]{escape(key)}[/] {escape(action)}"
            used += size
        return lines

    def _above_list(self, subtitle, header, notice, details, filterable):
        """Information, facts and keys as separate blocks of markup lines."""
        def plain(text):
            text = getattr(text, 'renderable', text)
            try:
                return text.plain if isinstance(text, Text) else Text.from_markup(str(text)).plain
            except MarkupError:
                return str(text)
        parts = [part for text in (subtitle, header, notice) if text for part in plain(text).replace('\n', ' ').split(' · ')]
        keys = [part for part in parts if re.match(r'(?:Enter|Esc|Tab|[a-z]): ', part)]
        info = ' · '.join(part for part in parts if part not in keys)
        if not any(part.startswith('Enter') for part in keys):
            keys.insert(0, 'Enter: select')
        if not any(part.startswith('Esc') for part in keys):
            keys.append('Esc: back')
        if filterable:
            keys.insert(len(keys) - keys[-1].startswith('Esc'), '/: filter')
        height, roomy = cli.CONSOLE.height, self._roomy()
        blocks = [self._wrapped(info)[:3], list(details or [])[:max(0, height - 14)],
                  self._key_lines(keys) if height >= 12 else []]
        lines = []
        for block in blocks:
            if block:
                lines += block + ([' '] if roomy else [])
        return lines

    def run_fzf(
        self,
        items: List[str],
        prompt: str = "❯ ",
        header: Optional[str] = None,
        title: Optional[str] = None,
        subtitle: Optional[str] = None,
        initial_index: int = 0,
        shortcuts: Optional[Dict] = None,
        notice: Any = None,
        multi: bool = False,
        details: Optional[List[str]] = None,
    ) -> Any:
        """Pick one row. ``details`` are extra lines of markup shown above the list."""
        if not items:
            return [] if multi else None

        cli.CONSOLE.clear()
        letters = [key for key in shortcuts or {} if len(key) == 1]
        above = self._above_list(subtitle, header, notice, details, bool(letters))

        if shutil.which("fzf"):
            try:
                cmd = [
                    "fzf",
                    # At 100% fzf closes the app's full-screen page when it ends.
                    "--height=99%",
                    "--layout=reverse",
                    "--border",
                    "--prompt=" + prompt,
                    "--pointer=❯",
                    "--info=inline",
                    "--ansi",
                ]
                if self._roomy():
                    cmd.append("--padding=1,2")
                if multi:
                    cmd.append("--multi")
                if initial_index:
                    position = max(0, min(initial_index, len(items) - 1)) + 1
                    cmd.append(f"--bind=load:pos({position})")
                expected_shortcuts = {
                    key: action for key, action in (shortcuts or {}).items()
                    if action != 'toggle-all'
                }
                if shortcuts:
                    for key, action in shortcuts.items():
                        does = "toggle-all" if action == 'toggle-all' else f"print({key})+accept-non-empty"
                        # Capital letters do the same, so Caps Lock is not a trap.
                        for name in dict.fromkeys((key, key.upper() if len(key) == 1 else key)):
                            cmd.append(f"--bind={name}:{does}")
                if letters:
                    # Typing (or "/") turns the letters back into text, so "house" does not
                    # press "o"; an arrow key ends the typing.
                    names = ",".join(dict.fromkeys(letters + [key.upper() for key in letters]))
                    cmd += [f"--bind=/:unbind({names},/)+change-prompt(Filter ❯ )",
                            f"--bind=change:unbind({names},/)",
                            f"--bind=down:down+rebind({names},/)", f"--bind=up:up+rebind({names},/)"]
                cmd += ["--bind=enter:accept-non-empty", "--color=header:-1"]

                def to_plain(text_str: str) -> str:
                    try:
                        return Text.from_markup(str(text_str)).plain
                    except Exception:
                        return str(text_str)

                def to_ansi(text_str: str) -> str:
                    try:
                        temp_c = Console(force_terminal=True, color_system="truecolor", width=1000)
                        with temp_c.capture() as capture:
                            temp_c.print(Text.from_markup(str(text_str)), end="")
                        return capture.get()
                    except Exception:
                        return to_plain(text_str)

                header_lines = ([f"[bold {self._color('primary')}]{escape(to_plain(title))}[/]"] if title else []) + above
                if self._roomy():
                    header_lines.insert(0, ' ')
                if header_lines:
                    cmd.append("--header=" + "\n".join(to_ansi(line) for line in header_lines))

                ansi_items = [to_ansi(str(item)) for item in items]
                input_data = "\n".join([f"{i+1}. {item}" for i, item in enumerate(ansi_items)])

                with subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=None,
                    text=True,
                    encoding="utf-8",
                ) as proc:
                    try:
                        out, _ = proc.communicate(input=input_data)
                    except BaseException:
                        # A failed transfer or Ctrl+C must not leave an fzf
                        # screen competing with the fallback picker.
                        if proc.poll() is None:
                            proc.kill()
                        proc.communicate()
                        raise
                    finally:
                        self._keep_screen()

                if proc.returncode == 0 and out.strip():
                    lines = [line for line in out.splitlines() if line.strip()]
                    pressed = lines.pop(0) if lines[0] in expected_shortcuts else ""
                    indices = []
                    for selected_line in lines:
                        match = re.match(r"^(\d+)\.", selected_line)
                        if match:
                            idx = int(match.group(1)) - 1
                            if 0 <= idx < len(items):
                                indices.append(idx)
                    if pressed in expected_shortcuts:
                        action = expected_shortcuts[pressed]
                        if isinstance(action, int):
                            return action
                        index = indices[0] if indices else None
                        return PickerAction(action, items[index] if index is not None else None, index)
                    if multi:
                        return indices
                    return indices[0] if indices else None
                elif proc.returncode == 130:
                    return [] if multi else None
            except Exception:
                logger.warning("fzf failed; using the built-in picker", exc_info=True)

        picker = cli.RichPicker(cli.CONSOLE, self.theme)
        return picker.pick(
            items,
            format_func=lambda x: str(x),
            title=title or "",
            initial_index=initial_index,
            shortcuts=shortcuts,
            multi=multi,
            details=above,
        )

    def run_fzf_objects(
        self,
        items: List[Any],
        format_func,
        prompt: str = "❯ ",
        title: Optional[str] = None,
        subtitle: Optional[str] = None,
        header: Optional[str] = None,
        initial_index: int = 0,
        shortcuts: Optional[Dict] = None,
        notice: Any = None,
        details: Optional[List[str]] = None,
    ) -> Optional[Any]:
        if not items:
            return None

        formatted_items = [format_func(item) for item in items]
        idx = self.run_fzf(
            formatted_items,
            prompt=prompt,
            header=header,
            title=title,
            subtitle=subtitle,
            initial_index=initial_index,
            shortcuts=shortcuts,
            notice=notice,
            details=details,
        )
        if isinstance(idx, PickerAction):
            item = items[idx.index] if idx.index is not None and 0 <= idx.index < len(items) else None
            return PickerAction(idx.action, item, idx.index)
        if idx is not None and 0 <= idx < len(items):
            return items[idx]
        return None

    def _motion(self):
        return self._preference('animations') and not getattr(self, 'no_animation', False)

    def _working(self, label):
        """Show that work is going on; without animations the text just stays still."""
        text = Text(label + " …", style=self.theme.get("primary", "cyan"))
        if self._motion():
            return cli.CONSOLE.status(text, spinner="dots")
        cli.CONSOLE.print(text)
        return nullcontext()

    async def _load_with_retry(self, label, operation, *args, empty_message=None):
        """Retry a recoverable operation without losing the current screen."""
        while True:
            error = None
            try:
                self.banner()
                with self._working(label):
                    result = await asyncio.to_thread(operation, *args)
                if result:
                    return result
            except Exception as exc:
                logger.warning("%s failed: %s", label, exc)
                error = explain(exc)
            what, advice = error or (empty_message or "Nothing is listed here right now.", "")
            latest = self._new_version()
            hint = [f'Version {latest} is available and may fix this: /update'] if latest else []
            if self.run_fzf(["Retry", "Back"], title=escape(what), details=self._wrapped(advice) + hint) != 0:
                return None


from . import cli  # noqa: E402  (last, because cli imports the class above)
