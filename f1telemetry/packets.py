"""Turn F1 25 UDP packets into plain values. No network, no files.

All layouts are little-endian and packed, and were checked against the sizes in
the official EA spec ("Data Output from F1 25 v3.pdf"). Wheel values are always
in the order rear left, rear right, front left, front right.
"""

import struct
from typing import NamedTuple

NUM_CARS = 22

HEADER_FMT = "<HBBBBBQfIIBB"
HEADER_SIZE = struct.calcsize(HEADER_FMT)  # 29

CAR_TELEMETRY_FMT = "<HfffBbHBBH4H4B4BH4f4B"
CAR_TELEMETRY_SIZE = struct.calcsize(CAR_TELEMETRY_FMT)  # 60

MOTION_FMT = "<ffffff6hffffff"
MOTION_SIZE = struct.calcsize(MOTION_FMT)  # 60

# The fields after penalties are only here to get the size per car right.
LAP_DATA_FMT = "<IIHBHBHBHBfffBBBBBBBBBBBBBBBHHBfB"
LAP_DATA_SIZE = struct.calcsize(LAP_DATA_FMT)  # 57

CAR_STATUS_FMT = "<BBBBBfffHHBBHBBBbfffBfffB"
CAR_STATUS_SIZE = struct.calcsize(CAR_STATUS_FMT)  # 55

# Sent for the player's car only: 61 floats.
MOTION_EX_FMT = "<61f"

# Only the fixed fields at the start; variable-length lists follow.
SESSION_HEAD_FMT = "<BbbBHBbB"

PID_MOTION = 0
PID_SESSION = 1
PID_LAP_DATA = 2
PID_CAR_TELEMETRY = 6
PID_CAR_STATUS = 7
PID_MOTION_EX = 13


class Header(NamedTuple):
    packet_format: int      # 2025 when the game is set to the 2025 format
    packet_id: int
    session_uid: int        # up to 64 bits, unsigned
    session_time: float     # seconds; goes back on a flashback
    frame: int              # goes back on a flashback
    overall_frame: int      # keeps counting through a flashback
    player_idx: int


class Packet(NamedTuple):
    header: Header
    cars: list | None = None        # one dict per car
    player: dict | None = None      # values only sent for the player's car
    session: dict | None = None


def decode_header(data):
    h = struct.unpack_from(HEADER_FMT, data, 0)
    return Header(h[0], h[5], h[6], h[7], h[8], h[9], h[10])


def _car_telemetry(data, off):
    f = struct.unpack_from(CAR_TELEMETRY_FMT, data, off)
    return {
        "speed": f[0],
        "throttle": f[1],
        "steer": f[2],
        "brake": f[3],
        "gear": f[5],
        "rpm": f[6],
        "drs": f[7],
        "revLightsPercent": f[8],
        "brakeTemps": list(f[10:14]),
        "tyreSurfaceTemps": list(f[14:18]),
        "tyreInnerTemps": list(f[18:22]),
        "engineTemp": f[22],
        "tyrePressures": [round(x, 1) for x in f[23:27]],
    }


def _lap_data(data, off):
    f = struct.unpack_from(LAP_DATA_FMT, data, off)
    # Times with a separate minutes field are sent as (milliseconds, minutes).
    return {
        "lastLapTimeMS": f[0],
        "currentLapTimeMS": f[1],
        "sector1TimeMS": f[2] + f[3] * 60000,
        "sector2TimeMS": f[4] + f[5] * 60000,
        "deltaToCarInFrontMS": f[6] + f[7] * 60000,
        "deltaToRaceLeaderMS": f[8] + f[9] * 60000,
        "lapDistance": f[10],
        "totalDistance": f[11],
        "carPosition": f[13],
        "currentLapNum": f[14],
        "pitStatus": f[15],
        "sector": f[17],
        "currentLapInvalid": f[18],
        "penalties": f[19],
    }


def _motion(data, off):
    f = struct.unpack_from(MOTION_FMT, data, off)
    return {
        "worldPositionX": f[0],
        "worldPositionZ": f[2],
        "yaw": f[15],
        "gForceLateral": round(f[12], 2),
        "gForceLongitudinal": round(f[13], 2),
    }


def _car_status(data, off):
    f = struct.unpack_from(CAR_STATUS_FMT, data, off)
    return {
        "frontBrakeBias": f[3],
        "fuelInTank": round(f[5], 2),
        "fuelRemainingLaps": round(f[7], 2),
        "actualTyreCompound": f[13],
        "visualTyreCompound": f[14],
        "tyresAgeLaps": f[15],
        "ersStoreEnergy": round(f[19], 0),
        "ersDeployMode": f[20],
    }


def _motion_ex(data):
    f = struct.unpack_from(MOTION_EX_FMT, data, HEADER_SIZE)
    return {
        "wheelSpeed": [round(x, 2) for x in f[12:16]],       # m/s
        "wheelSlipRatio": [round(x, 3) for x in f[16:20]],
    }


def _session(data):
    f = struct.unpack_from(SESSION_HEAD_FMT, data, HEADER_SIZE)
    return {
        "weather": f[0],
        "trackTemperature": f[1],
        "airTemperature": f[2],
        "totalLaps": f[3],
        "trackLength": f[4],
        "sessionType": f[5],
        "trackId": f[6],
        "formula": f[7],
    }


_PER_CAR = {
    PID_MOTION: (_motion, MOTION_SIZE),
    PID_LAP_DATA: (_lap_data, LAP_DATA_SIZE),
    PID_CAR_TELEMETRY: (_car_telemetry, CAR_TELEMETRY_SIZE),
    PID_CAR_STATUS: (_car_status, CAR_STATUS_SIZE),
}


def decode(data):
    """Decode one packet, or return None for a type the app does not use.
    Raises struct.error if the packet is cut short."""
    header = decode_header(data)
    pid = header.packet_id
    if pid in _PER_CAR:
        read, size = _PER_CAR[pid]
        return Packet(header, cars=[read(data, HEADER_SIZE + i * size)
                                    for i in range(NUM_CARS)])
    if pid == PID_MOTION_EX:
        return Packet(header, player=_motion_ex(data))
    if pid == PID_SESSION:
        return Packet(header, session=_session(data))
    return None
