"""Lap times, sectors and lockups from the player's recorded rows.

Everything here takes a table of the player's rows in the order they were
recorded, and never changes it.
"""

import numpy as np

# A wheel turning much slower than the car is moving, while braking, is locked.
# Wheel slip goes negative under braking. This value is still a guess.
LOCKUP_SLIP_THRESHOLD = -0.20

LOCKUP_COLS = ["lockup_RL", "lockup_RR", "lockup_FL", "lockup_FR"]

# Everything this module reads, so callers can load just these.
COLUMNS = [
    "sessionTime", "frameId", "currentLapNum", "lapDistance", "currentLapInvalid",
    "lastLapTimeMS", "sector1TimeMS", "sector2TimeMS", "speed", "throttle", "brake",
    "worldPositionX", "worldPositionZ", *LOCKUP_COLS,
]


def compute_lockups(slip_ratio, brake):
    """One True or False per wheel."""
    braking = brake > 0.05
    return [bool(braking and slip < LOCKUP_SLIP_THRESHOLD) for slip in slip_ratio]


def _any_lockup(rows):
    # Empty cells (no wheel data yet) count as not locked.
    return (rows[LOCKUP_COLS] == True).any(axis=1).to_numpy()  # noqa: E712


def _count_lockups(locked):
    """One long skid counts once, not once per row."""
    if len(locked) == 0:
        return 0
    return int((locked[1:] & ~locked[:-1]).sum() + int(locked[0]))


def drop_undone(player):
    """Leave out driving that was undone by a flashback. The game's frame number
    goes back with the car, so a row was undone if a later row has the same or a
    lower number. Files from older versions have no frame numbers."""
    if "frameId" not in player or player["frameId"].isna().any() or len(player) < 2:
        return player
    ids = player["frameId"].to_numpy(dtype=float)
    lowest_after = np.minimum.accumulate(ids[::-1])[::-1][1:]
    return player[np.append(ids[:-1] < lowest_after, True)]


def lap_summaries(player):
    """One entry per lap: times, lockups, top speed."""
    player = drop_undone(player)
    out = []
    numbers = sorted(int(n) for n in player["currentLapNum"].dropna().unique() if n > 0)
    for n in numbers:
        rows = player[player["currentLapNum"] == n]
        after = player[player["currentLapNum"] == n + 1]
        # A lap's time only shows up once the next lap has started.
        lap_ms = int(after["lastLapTimeMS"].iloc[0]) if len(after) else None
        s1 = int(rows["sector1TimeMS"].max() or 0) or None
        s2 = int(rows["sector2TimeMS"].max() or 0) or None
        s3 = None
        if lap_ms and s1 and s2 and 0 < lap_ms - s1 - s2 < lap_ms:
            s3 = lap_ms - s1 - s2
        out.append({
            "lap": n,
            "lapTimeMS": lap_ms,        # None: the lap was not finished
            "sector1MS": s1,
            "sector2MS": s2,
            "sector3MS": s3,
            "lockups": _count_lockups(_any_lockup(rows)),
            "maxSpeed": int(rows["speed"].max() or 0),
            "invalid": bool((rows["currentLapInvalid"] == 1).any()),
            "frames": int(len(rows)),
        })
    return out


def _zones(dist, locked):
    """Stretches of track with a wheel locked, as [start, end] distances."""
    zones, start = [], None
    for d, is_locked in zip(dist, locked):
        if is_locked and start is None:
            start = d
        elif not is_locked and start is not None:
            zones.append([start, d])
            start = None
    if start is not None:
        zones.append([start, dist[-1]])
    return zones


def lap_traces(player, lap):
    """What the lap review charts draw for one lap, or None if it is not there."""
    player = drop_undone(player)
    rows = player[player["currentLapNum"] == lap].sort_values("lapDistance")
    if rows.empty:
        return None

    def values(name, digits):
        return [round(float(x), digits) for x in rows[name].fillna(0)]

    dist = values("lapDistance", 1)
    locked = [bool(x) for x in _any_lockup(rows)]
    return {
        "lap": lap,
        "dist": dist,
        "speed": values("speed", 0),
        "throttle": values("throttle", 3),
        "brake": values("brake", 3),
        "x": values("worldPositionX", 1),
        "z": values("worldPositionZ", 1),
        "lockup": locked,
        "lockupZones": _zones(dist, locked),
    }
