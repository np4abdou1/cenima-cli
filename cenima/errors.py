"""Say what went wrong, and what to do about it, without technical terms."""
import re

ADDRESS_HELP = 'If other websites open normally, try /settings → Provider → Site address, or another provider.'
_HTTP = re.compile(r'\b(?:HTTP(?: Error)?|status(?: code)?)\D{0,3}(\d{3})\b', re.I)
_CASES = (
    (r'no space left|disk full|not enough space|winerror 112',
     'Your disk is full', 'Free some space, then retry.'),
    (r'could not resolve|getaddrinfo|name or service|name resolution|nodename|curl: \(6\)',
     'The site could not be found', 'Check your internet connection, then retry. ' + ADDRESS_HELP),
    (r'timed out|timeout|curl: \(28\)',
     'The site took too long to answer', 'It may be busy or your connection may be slow. Wait a moment, then retry.'),
    (r'\bssl\b|certificate|\btls\b|curl: \((?:35|60)\)',
     'A secure connection could not be made',
     'Check that your computer shows the right date and time, and pause any VPN, then retry.'),
    (r'layout|section was not found|not recognized',
     'The site changed and this page cannot be read', 'Other pages may still work. An update of cenima-cli may be needed.'),
    (r'refused|reset by|unreachable|did not answer|connection|curl: \((?:7|52|55|56)\)',
     'The site could not be reached', 'Check your internet connection, then retry. ' + ADDRESS_HELP),
)


def _http(code):
    if code in (401, 403, 451):
        return 'The site refused the request', 'Wait a few minutes, or turn a VPN on or off, then retry.'
    if code in (404, 410):
        return 'This page no longer exists', 'Search for the title again; it may have moved to a new page.'
    if code == 429:
        return 'The site is asking us to slow down', 'Wait a few minutes, then retry.'
    if code >= 500:
        return 'The site is having problems', 'This is not caused by your computer. Try again later.'
    return None


def explain(error):
    """(what happened, what to do) for an exception or its text."""
    text = ' '.join(str(error).split())
    if hasattr(error, 'advice'):
        return text, error.advice
    match = _HTTP.search(text)
    known = _http(int(match[1])) if match else None
    if known:
        return known
    for pattern, what, advice in _CASES:
        if re.search(pattern, text, re.I):
            return what, advice
    if isinstance(error, (ConnectionError, TimeoutError)):
        return _CASES[-1][1:]
    if text.startswith('This version of cenima-cli cannot open'):
        return text, 'It was saved by a newer version. Update with /update.'
    detail = f' ({text[:120]})' if text else ''
    return 'Something went wrong', f'Retry, or run /doctor to check this computer.{detail}'
