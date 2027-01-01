"""Numbers, sizes and times as text."""
import re


def format_seconds(secs: float) -> str:
    if not secs or secs < 0:
        return "00:00"
    m, s = divmod(int(secs), 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def parse_number(value) -> float:
    match = re.search(r'\d+(?:\.\d+)?', str(value if value is not None else ''))
    return float(match.group()) if match else float('inf')


def format_size(size) -> str:
    size = float(size or 0)
    for unit in ('B', 'KB', 'MB'):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"
