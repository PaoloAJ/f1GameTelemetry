"""Finds recorded sessions and loads them, whatever format they are in.

    recording_X.db      still being recorded, or not converted yet
    saved_X.parquet     finished
    session_X.parquet   left unfinished by older versions
"""

import re
import sqlite3
from pathlib import Path

import pandas as pd
import pyarrow as pa

from .columns import COLUMNS
from .converter import saved_path

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"

# Only names like these are ever opened, so a request cannot reach other files.
SAFE_NAME = re.compile(r"(saved|session)_[0-9_]+\.parquet|recording_[0-9_]+\.db")

_BOOLS = [name for name, kind in COLUMNS if kind == "bool"]


class UnreadableRecording(Exception):
    """The file is damaged."""


def list_recordings(log_dir):
    """Newest first. `saved` is False for one that is not finished."""
    found = []
    for path in Path(log_dir).glob("*"):
        if not SAFE_NAME.fullmatch(path.name):
            continue
        if path.suffix == ".db" and saved_path(path).exists():
            continue
        try:
            info = path.stat()
        except FileNotFoundError:
            continue        # converted while we were looking
        found.append({
            "file": path.name,
            "saved": path.name.startswith("saved_"),
            "mtime": info.st_mtime,
            "sizeKB": round(info.st_size / 1024),
        })
    return sorted(found, key=lambda f: f["mtime"], reverse=True)


def resolve(name, log_dir):
    """The file for a name from list_recordings, even if it has been converted
    since. ValueError if it is not a recording's name."""
    if not SAFE_NAME.fullmatch(name):
        raise ValueError("bad filename")
    path = Path(log_dir) / name
    if path.suffix == ".db" and saved_path(path).exists():
        return saved_path(path)
    return path


def load_player(path):
    """The player's rows, in the order they were recorded."""
    try:
        if path.suffix != ".db":
            rows = pd.read_parquet(path, filters=[("isPlayer", "==", True)])
        else:
            rows = _read_db(path)
    except (sqlite3.Error, FileNotFoundError) as e:
        if path.suffix == ".db" and saved_path(path).exists():
            return load_player(saved_path(path))    # converted just now
        if not path.exists():
            raise FileNotFoundError(path.name) from e
        raise UnreadableRecording(path.name) from e
    except (pa.ArrowException, OSError) as e:
        raise UnreadableRecording(path.name) from e
    return rows.sort_values("sessionTime", kind="stable").reset_index(drop=True)


def _read_db(path):
    if not path.exists():
        raise FileNotFoundError(path.name)
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        rows = pd.read_sql_query(
            "select * from frames where isPlayer = 1 order by rowid", db)
    except pd.errors.DatabaseError as e:
        raise sqlite3.DatabaseError(str(e)) from e
    finally:
        db.close()
    for name in _BOOLS:     # SQLite stores these as 0 and 1
        rows[name] = rows[name].map({0: False, 1: True})
    return rows
