"""Made-up F1 25 packets, so tests can drive the app without the game.

The layouts are written out here on purpose, not imported from the app: if the
app's decoding breaks, these packets must not break with it.
"""

import struct

NUM_CARS = 22
MOTION, SESSION, LAP, TELEMETRY, STATUS, MOTION_EX = 0, 1, 2, 6, 7, 13

HEADER = "<HBBBBBQfIIBB"
LAP_CAR = "<IIHBHBHBHBfffBBBBBBBBBBBBBBBHHBfB"
TELEMETRY_CAR = "<HfffBbHBBH4H4B4BH4f4B"
MOTION_CAR = "<ffffff6hffffff"
STATUS_CAR = "<BBBBBfffHHBBHBBBbfffBfffB"

DEFAULTS = {
    "speed": 200, "throttle": 0.5, "steer": 0.0, "brake": 0.0, "gear": 6,
    "rpm": 11000, "drs": 0, "revLightsPercent": 50,
    "brakeTemps": [400, 401, 402, 403],
    "tyreSurfaceTemps": [90, 91, 92, 93], "tyreInnerTemps": [95, 96, 97, 98],
    "engineTemp": 100, "tyrePressures": [22.0, 22.5, 23.0, 23.5],
    "lastLapTimeMS": 0, "currentLapTimeMS": 0,
    "sector1TimeMS": 0, "sector2TimeMS": 0,
    "lapDistance": 0.0, "totalDistance": 0.0,
    "carPosition": 1, "currentLapNum": 1, "pitStatus": 0, "sector": 0,
    "currentLapInvalid": 0, "penalties": 0,
    "worldPositionX": 0.0, "worldPositionZ": 0.0, "yaw": 0.0,
    "gForceLateral": 0.0, "gForceLongitudinal": 0.0,
    "frontBrakeBias": 55, "fuelInTank": 40.0, "fuelRemainingLaps": 12.0,
    "actualTyreCompound": 16, "visualTyreCompound": 16, "tyresAgeLaps": 3,
    "ersStoreEnergy": 2_000_000.0, "ersDeployMode": 1,
    "wheelSpeed": [55.0, 55.0, 55.0, 55.0],
    "wheelSlipRatio": [0.0, 0.0, 0.0, 0.0],
    "weather": 0, "trackTemperature": 30, "airTemperature": 20,
    "totalLaps": 3, "trackLength": 1050, "sessionType": 18, "trackId": 5,
    "formula": 0,
}


def _split(ms):
    return ms % 60000, ms // 60000


def _lap(v):
    return struct.pack(
        LAP_CAR, v["lastLapTimeMS"], v["currentLapTimeMS"],
        *_split(v["sector1TimeMS"]), *_split(v["sector2TimeMS"]),
        0, 0, 0, 0,
        v["lapDistance"], v["totalDistance"], 0.0,
        v["carPosition"], v["currentLapNum"], v["pitStatus"], 0,
        v["sector"], v["currentLapInvalid"], v["penalties"],
        *[0] * 8, 0, 0, 0, 0.0, 0)


def _telemetry(v):
    return struct.pack(
        TELEMETRY_CAR, v["speed"], v["throttle"], v["steer"], v["brake"], 0,
        v["gear"], v["rpm"], v["drs"], v["revLightsPercent"], 0,
        *v["brakeTemps"], *v["tyreSurfaceTemps"], *v["tyreInnerTemps"],
        v["engineTemp"], *v["tyrePressures"], 0, 0, 0, 0)


def _motion(v):
    return struct.pack(
        MOTION_CAR, v["worldPositionX"], 0.0, v["worldPositionZ"], 0.0, 0.0, 0.0,
        *[0] * 6, v["gForceLateral"], v["gForceLongitudinal"], 0.0,
        v["yaw"], 0.0, 0.0)


def _status(v):
    return struct.pack(
        STATUS_CAR, 0, 0, 0, v["frontBrakeBias"], 0, v["fuelInTank"], 110.0,
        v["fuelRemainingLaps"], 13000, 4000, 8, 0, 0,
        v["actualTyreCompound"], v["visualTyreCompound"], v["tyresAgeLaps"], 0,
        0.0, 0.0, v["ersStoreEnergy"], v["ersDeployMode"], 0.0, 0.0, 0.0, 0)


PER_CAR = {LAP: _lap, TELEMETRY: _telemetry, MOTION: _motion, STATUS: _status}
TRAILING = {LAP: 2, TELEMETRY: 3}


def packet(pid, *, uid=1, time=0.0, frame=0, overall=None, player=0, fmt=2025,
           cars=None, **player_values):
    """One packet. `cars` sets values per car; keyword values go to the player."""
    header = struct.pack(HEADER, fmt, 25, 1, 0, 1, pid, uid, time, frame,
                         frame if overall is None else overall, player, 255)
    cars = cars or {}

    def values(i):
        extra = player_values if i == player else {}
        return {**DEFAULTS, **cars.get(i, {}), **extra}

    if pid in PER_CAR:
        body = b"".join(PER_CAR[pid](values(i)) for i in range(NUM_CARS))
        return header + body + bytes(TRAILING.get(pid, 0))
    v = values(player)
    if pid == SESSION:
        return header + struct.pack(
            "<BbbBHBbB", v["weather"], v["trackTemperature"], v["airTemperature"],
            v["totalLaps"], v["trackLength"], v["sessionType"], v["trackId"],
            v["formula"]) + bytes(700)
    if pid == MOTION_EX:
        return header + struct.pack(
            "<61f", *[0.0] * 12, *v["wheelSpeed"], *v["wheelSlipRatio"], *[0.0] * 41)
    return header + bytes(64)


def moment(frame, lap, dist, *, uid=1, time=None, overall=None, total=None,
           **player_values):
    """One packet of each type the app decodes, in the order the game sends them."""
    time = frame / 60 if time is None else time
    total = (lap - 1) * 1050 + dist if total is None else total
    cars = {i: {"lapDistance": float(dist), "totalDistance": float(total),
                "currentLapNum": lap, "carPosition": i + 1,
                "worldPositionX": float(dist), "worldPositionZ": float(i)}
            for i in range(NUM_CARS)}
    return [packet(pid, uid=uid, time=time, frame=frame, overall=overall,
                   cars=cars, **player_values)
            for pid in (MOTION, SESSION, LAP, TELEMETRY, STATUS, MOTION_EX)]


def drive(laps, *, frames_per_lap=150, lap_ms=92000, uid=1, first_frame=0):
    """A steady drive. Sectors 1 and 2 take 30 and 31 seconds, and all four
    wheels lock once per lap."""
    for n in range(laps * frames_per_lap):
        lap, k = n // frames_per_lap + 1, n % frames_per_lap
        part = k / frames_per_lap
        locked = 0.40 < part < 0.45
        yield moment(
            first_frame + n, lap, k * 1050 / frames_per_lap, uid=uid,
            speed=200 + k % 100, brake=0.8 if 0.35 < part < 0.5 else 0.0,
            wheelSlipRatio=[-0.4 if locked else 0.0] * 4,
            currentLapTimeMS=int(part * lap_ms),
            lastLapTimeMS=lap_ms if lap > 1 else 0,
            sector1TimeMS=30000 if part > 1 / 3 else 0,
            sector2TimeMS=31000 if part > 2 / 3 else 0,
            sector=int(part * 3))
