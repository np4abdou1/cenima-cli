"""Keep every test away from the developer's real settings, queue and log."""
import atexit
import os
import shutil
import tempfile

import pytest

_state = tempfile.mkdtemp(prefix='cenima-tests-')
os.environ['CENIMA_CONFIG_DIR'] = _state


def _cleanup():
    import logging
    logging.shutdown()
    shutil.rmtree(_state, ignore_errors=True)


atexit.register(_cleanup)


@pytest.fixture(autouse=True)
def no_update_check(monkeypatch):
    """No test asks GitHub for the latest release by itself."""
    monkeypatch.setattr('cenima.updates.UpdateChecker.check_in_background', lambda self: None)


@pytest.fixture(autouse=True)
def player_is_installed(monkeypatch):
    """Tests replace the player itself, so a machine without mpv must behave the same."""
    monkeypatch.setattr('cenima.cli.CinemaCLI.check_deps', lambda self: True)
