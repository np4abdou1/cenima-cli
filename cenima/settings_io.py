"""Validated, redacted settings import/export."""

import json
from pathlib import Path

from .preferences import PREFERENCES, check

SCHEMA_VERSION = 1
SENSITIVE_KEYS = ('token', 'password', 'secret', 'cookie', 'authorization', 'credential')
# mpv options can load scripts, so a file from someone else must never set them.
SAFE_KEYS = tuple(key for key in PREFERENCES if key != 'mpv_args')
# Written by earlier releases, which never used them.
RETIRED_KEYS = ('simple_mode', 'send_headers', 'referer', 'user_agent', 'cache_pause', 'subtitle_preference')


def _redact(value):
    if isinstance(value, dict):
        return {key: '[REDACTED]' if any(word in key.lower() for word in SENSITIVE_KEYS)
                else _redact(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_redact(child) for child in value]
    return value


def export_settings(config):
    data = config.to_dict() if hasattr(config, 'to_dict') else dict(config)
    safe = {key: data[key] for key in SAFE_KEYS if key in data}
    return {'schema': SCHEMA_VERSION, 'settings': _redact(safe)}


def write_settings_export(config, path):
    path = Path(path).expanduser()
    payload = export_settings(config)
    from .atomic import atomic_write_json
    atomic_write_json(path, payload)
    return path


def validate_settings_payload(payload):
    if not isinstance(payload, dict) or payload.get('schema') != SCHEMA_VERSION:
        raise ValueError('Unsupported settings file; expected schema version 1.')
    settings = payload.get('settings')
    if not isinstance(settings, dict):
        raise ValueError('Settings file has no valid settings object.')
    unknown = set(settings) - set(SAFE_KEYS) - set(RETIRED_KEYS)
    if unknown:
        raise ValueError('Settings file contains unsupported keys: ' + ', '.join(sorted(unknown)))
    return {key: check(key, value) for key, value in settings.items() if key in SAFE_KEYS}


def read_settings_import(path):
    path = Path(path).expanduser()
    payload = json.loads(path.read_text(encoding='utf-8'))
    return validate_settings_payload(payload)


def apply_settings(config, settings):
    """Set every value or none: a failed save restores what was there."""
    previous = {key: getattr(config, key) for key in settings}
    for key, value in settings.items():
        setattr(config, key, value)
    if not config.save():
        for key, value in previous.items():
            setattr(config, key, value)
        raise OSError('Could not save the settings.')
