"""The one list of what is recorded for each car, used for writing and reading."""

WHEELS = ("RL", "RR", "FL", "FR")

_FRAME = [
    ("carIndex", "int"), ("isPlayer", "bool"),
    ("sessionTime", "float"),       # seconds since the recording began
    ("gameTime", "float"),          # the game's clock; goes back on a flashback
    ("frameId", "int"),             # goes back on a flashback
    ("overallFrameId", "int"),
]

_CAR = [
    ("currentLapNum", "int"), ("lapDistance", "float"), ("totalDistance", "float"),
    ("carPosition", "int"), ("sector", "int"), ("currentLapInvalid", "int"),
    ("lastLapTimeMS", "int"), ("currentLapTimeMS", "int"),
    ("sector1TimeMS", "int"), ("sector2TimeMS", "int"),
    ("pitStatus", "int"), ("penalties", "int"),
    ("speed", "int"), ("throttle", "float"), ("brake", "float"), ("steer", "float"),
    ("gear", "int"), ("rpm", "int"), ("drs", "int"),
    ("worldPositionX", "float"), ("worldPositionZ", "float"), ("yaw", "float"),
    ("gForceLateral", "float"), ("gForceLongitudinal", "float"),
    ("frontBrakeBias", "int"), ("fuelInTank", "float"), ("fuelRemainingLaps", "float"),
    ("actualTyreCompound", "int"), ("visualTyreCompound", "int"), ("tyresAgeLaps", "int"),
    ("ersStoreEnergy", "float"), ("ersDeployMode", "int"),
]

# Lists of four, recorded as one column per wheel: {field: (column, type)}.
# Speed, slip and lockups only exist for the player's car.
WHEEL_GROUPS = {
    "tyreSurfaceTemps": ("tyreSurfTemp", "int"),
    "tyreInnerTemps": ("tyreInnerTemp", "int"),
    "tyrePressures": ("tyrePressure", "float"),
    "brakeTemps": ("brakeTemp", "int"),
    "wheelSpeed": ("wheelSpeed", "float"),
    "wheelSlipRatio": ("wheelSlip", "float"),
    "lockups": ("lockup", "bool"),
}

_SESSION = [
    ("trackId", "int"), ("trackLength", "int"), ("weather", "int"),
    ("trackTemperature", "int"), ("airTemperature", "int"), ("sessionType", "int"),
]

COLUMNS = [
    *_FRAME, *_CAR,
    *[(f"{name}_{w}", kind) for name, kind in WHEEL_GROUPS.values() for w in WHEELS],
    *_SESSION,
]

_CAR_FIELDS = [name for name, _ in _CAR]
_SESSION_FIELDS = [name for name, _ in _SESSION]
_NO_WHEELS = (None,) * 4


def row(frame, car_idx, seconds):
    """One car's values at one moment, in the order of COLUMNS."""
    car = frame.cars[car_idx]
    out = [car_idx, car_idx == frame.player_idx, round(seconds, 3),
           frame.game_time, frame.frame_id, frame.overall_frame_id]
    out += [car.get(f) for f in _CAR_FIELDS]
    for field in WHEEL_GROUPS:
        out += car.get(field) or _NO_WHEELS
    out += [frame.session.get(f) for f in _SESSION_FIELDS]
    return tuple(out)
