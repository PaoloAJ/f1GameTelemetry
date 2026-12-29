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
import pyarrow.parquet as pq

from .columns import COLUMNS
from .converter import saved_path

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"

# Only names like these are ever opened, so a request cannot reach other files.
SAFE_NAME = re.compile(r"(saved|session)_[0-9_]+\.parquet|recording_[0-9_]+\.db")

# Rows turned into Python values in one go. Nothing else can run meanwhile, so a big
# number here makes the live dashboard stutter while a running race is opened.
CHUNK = 2000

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


def load_player(path, columns=None):
    """The player's rows, in the order they were recorded. Pass `columns` to load
    only those; any the file does not have are left out."""
    try:
        read = _read_db if path.suffix == ".db" else _read_parquet
        rows = read(path, columns)
    except (sqlite3.Error, FileNotFoundError) as e:
        if path.suffix == ".db" and saved_path(path).exists():
            return load_player(saved_path(path), columns)    # converted just now
        if not path.exists():
            raise FileNotFoundError(path.name) from e
        raise UnreadableRecording(path.name) from e
    except (pa.ArrowException, OSError) as e:
        raise UnreadableRecording(path.name) from e
    return rows.sort_values("sessionTime", kind="stable").reset_index(drop=True)


def _read_parquet(path, columns):
    if columns:
        present = pq.read_schema(path).names
        columns = [c for c in columns if c in present]
    return pd.read_parquet(path, columns=columns, filters=[("isPlayer", "==", True)])


def _read_db(path, columns):
    if not path.exists():
        raise FileNotFoundError(path.name)
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        rows = pd.concat(pd.read_sql_query(
            f"select {', '.join(columns or ['*'])} from frames where isPlayer = 1 order by rowid",
            db, chunksize=CHUNK), ignore_index=True)
    except pd.errors.DatabaseError as e:
        raise sqlite3.DatabaseError(str(e)) from e
    finally:
        db.close()
    for name in rows.columns.intersection(_BOOLS):      # SQLite stores these as 0 and 1
        rows[name] = rows[name].map({0: False, 1: True})
    return rows
