"""Marks a recording as in use, so another copy of the app leaves it alone.

The mark is a locked file next to it, recording_<time>.db.lock. The system drops the
lock when the program holding it ends, even if it was killed.
"""

try:
    import fcntl
except ImportError:
    fcntl = None        # Windows, which does not let us delete a file in use anyway


class InUse(Exception):
    """Another program is using this recording."""


class Mark:
    def __init__(self, db):
        """Mark the recording. Raises InUse if another program already has."""
        self._path = _path(db)
        self._file = open(self._path, "a")
        if not _lock(self._file):
            self._file.close()
            raise InUse(f"another copy of the app is still using {db.name}")

    def remove(self):
        if not self._file.closed:
            self._path.unlink(missing_ok=True)
            self._file.close()


def is_in_use(db):
    try:
        with open(_path(db), "r") as file:
            return not _lock(file)
    except FileNotFoundError:
        return False


def _path(db):
    return db.with_name(db.name + ".lock")


def _lock(file):
    if fcntl:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        except OSError:
            pass        # this disk has no locks
    return True
