"""Review API: read saved session logs and summarize them per lap.

Serves the review page (static/review.html) with JSON derived from the
Parquet files logger.py writes:

    GET /api/sessions              -> list of saved/in-progress session files
    GET /api/laps?file=<name>      -> per-lap summaries for the player
    GET /api/lapdata?file=&lap=N   -> per-frame traces + lockup zones for a lap

The lap summaries reuse the same derivations the live server shows:
sector3 = lapTime - S1 - S2, and a lockup = wheelSlip strongly negative under
braking (already computed per-frame into the lockup_* columns by server.py).
"""

import glob
import json
import os
import re
from http.server import SimpleHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

import pandas as pd

LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")

# Only these filenames are ever opened — no path traversal.
SAFE_NAME = re.compile(r"^(saved|session)_[0-9_]+\.parquet$")

LOCKUP_COLS = ["lockup_RL", "lockup_RR", "lockup_FL", "lockup_FR"]


def list_sessions():
    files = sorted(
        glob.glob(os.path.join(LOG_DIR, "saved_*.parquet"))
        + glob.glob(os.path.join(LOG_DIR, "session_*.parquet")),
        key=os.path.getmtime, reverse=True)
    out = []
    for f in files:
        out.append({
            "file": os.path.basename(f),
            "saved": os.path.basename(f).startswith("saved_"),
            "mtime": os.path.getmtime(f),
            "sizeKB": round(os.path.getsize(f) / 1024),
        })
    return out


def _load_player(fname):
    if not SAFE_NAME.match(fname):
        raise ValueError("bad filename")
    path = os.path.join(LOG_DIR, fname)
    df = pd.read_parquet(path)
    df = df[df["isPlayer"] == True].copy()          # noqa: E712
    df = df.sort_values("sessionTime").reset_index(drop=True)
    # Any-wheel lockup per frame (columns are None for frames without MotionEx).
    lk = df[LOCKUP_COLS].fillna(False).astype(bool)
    df["lockupAny"] = lk.any(axis=1)
    return df


def _lockup_events(lap_df):
    """Count rising edges of lockupAny (one skid = one event, not N frames)."""
    a = lap_df["lockupAny"].to_numpy()
    if len(a) == 0:
        return 0
    rising = (a[1:] & ~a[:-1]).sum() + int(a[0])
    return int(rising)


def lap_summaries(fname):
    df = _load_player(fname)
    laps = []
    lap_nums = sorted(int(n) for n in df["currentLapNum"].dropna().unique() if n > 0)
    for n in lap_nums:
        cur = df[df["currentLapNum"] == n]
        nxt = df[df["currentLapNum"] == n + 1]
        # Lap N's time appears as lastLapTimeMS once lap N+1 starts.
        lap_time = int(nxt["lastLapTimeMS"].iloc[0]) if len(nxt) else None
        s1 = int(cur["sector1TimeMS"].max() or 0) or None
        s2 = int(cur["sector2TimeMS"].max() or 0) or None
        s3 = None
        if lap_time and s1 and s2 and 0 < lap_time - s1 - s2 < lap_time:
            s3 = lap_time - s1 - s2
        laps.append({
            "lap": n,
            "lapTimeMS": lap_time,          # None => lap not completed
            "sector1MS": s1,
            "sector2MS": s2,
            "sector3MS": s3,
            "lockups": _lockup_events(cur),
            "maxSpeed": int(cur["speed"].max() or 0),
            "invalid": bool((cur["currentLapInvalid"] == 1).any()),
            "frames": int(len(cur)),
        })
    return laps


def lap_data(fname, lap):
    df = _load_player(fname)
    cur = df[df["currentLapNum"] == lap].sort_values("lapDistance")
    if cur.empty:
        return None

    def col(name, r=None):
        v = cur[name].fillna(0)
        return [round(float(x), r) if r is not None else float(x) for x in v]

    dist = col("lapDistance", 1)
    lock = cur["lockupAny"].tolist()

    # Contiguous lockup zones as [startDist, endDist] for chart bands.
    zones = []
    start = None
    for d, is_l in zip(dist, lock):
        if is_l and start is None:
            start = d
        elif not is_l and start is not None:
            zones.append([start, d])
            start = None
    if start is not None:
        zones.append([start, dist[-1]])

    return {
        "lap": lap,
        "dist": dist,
        "speed": col("speed", 0),
        "throttle": col("throttle", 3),
        "brake": col("brake", 3),
        "x": col("worldPositionX", 1),
        "z": col("worldPositionZ", 1),
        "lockup": lock,
        "lockupZones": zones,
    }


class ReviewHandler(SimpleHTTPRequestHandler):
    """Static files + /api/* JSON endpoints."""

    def do_GET(self):
        parsed = urlparse(self.path)
        if not parsed.path.startswith("/api/"):
            return super().do_GET()
        try:
            q = parse_qs(parsed.query)
            if parsed.path == "/api/sessions":
                body = list_sessions()
            elif parsed.path == "/api/laps":
                body = lap_summaries(q["file"][0])
            elif parsed.path == "/api/lapdata":
                body = lap_data(q["file"][0], int(q["lap"][0]))
            else:
                self.send_error(404)
                return
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (KeyError, ValueError, IndexError) as e:
            self.send_error(400, str(e))
        except FileNotFoundError:
            self.send_error(404, "session file not found")

    def log_message(self, *args):
        pass  # keep the console quiet
