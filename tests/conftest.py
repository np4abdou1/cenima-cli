"""Keep every test away from the developer's real settings, queue and log."""
import atexit
import os
import shutil
import tempfile

_state = tempfile.mkdtemp(prefix='cenima-tests-')
os.environ['CENIMA_CONFIG_DIR'] = _state


def _cleanup():
    import logging
    logging.shutdown()
    shutil.rmtree(_state, ignore_errors=True)


atexit.register(_cleanup)
