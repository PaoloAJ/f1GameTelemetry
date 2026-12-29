"""Finds recorded sessions and loads them."""

import re
from pathlib import Path

import pandas as pd

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"

# Only names like this are ever opened, so a request cannot reach other files.
SAFE_NAME = re.compile(r"(saved|session)_[0-9_]+\.parquet")


def list_recordings(log_dir):
    """Newest first. `saved` is False for one that was never finished."""
    files = [f for f in Path(log_dir).glob("*.parquet") if SAFE_NAME.fullmatch(f.name)]
    files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    return [{
        "file": f.name,
        "saved": f.name.startswith("saved_"),
        "mtime": f.stat().st_mtime,
        "sizeKB": round(f.stat().st_size / 1024),
    } for f in files]


def resolve(name, log_dir):
    """The file for a name from list_recordings. ValueError if it is not one."""
    if not SAFE_NAME.fullmatch(name):
        raise ValueError("bad filename")
    return Path(log_dir) / name


def load_player(path):
    """The player's rows, in the order they were recorded."""
    df = pd.read_parquet(path)
    df = df[df["isPlayer"] == True]  # noqa: E712
    return df.sort_values("sessionTime", kind="stable").reset_index(drop=True)
