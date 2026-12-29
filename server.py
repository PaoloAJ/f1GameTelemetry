"""F1 25 telemetry server.

Receives UDP packets from the F1 25 game, decodes the packets a dashboard
cares about (CarTelemetry, LapData, Motion), and broadcasts the player's car
state as JSON to any connected browser over a WebSocket.

Architecture (from SKILL.md):

    F1 25 (PC) --UDP--> this server --WebSocket--> browser dashboard

Run:  python3 server.py
Then open http://localhost:8000 in a browser.
"""

import asyncio
import json
import socket
import struct
import subprocess
import signal
import time
from functools import partial
import os
import threading
from http.server import ThreadingHTTPServer

import websockets

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

UDP_HOST = "0.0.0.0"
UDP_PORT = 20777          # match the in-game UDP Port
WS_PORT = 8765            # browser connects here
HTTP_PORT = 8000          # serves static/index.html

# ---------------------------------------------------------------------------
# Packet formats (little-endian, packed).
# All struct strings verified against the official EA spec
# ("Data Output from F1 25 v3.pdf") by cross-checking calcsize against the
# spec's stated packet sizes. Wheel arrays are always RL, RR, FL, FR.
# ---------------------------------------------------------------------------

HEADER_FMT = "<HBBBBBQfIIBB"
HEADER_SIZE = struct.calcsize(HEADER_FMT)  # 29

CAR_TELEMETRY_FMT = "<HfffBbHBBH4H4B4BH4f4B"
CAR_TELEMETRY_SIZE = struct.calcsize(CAR_TELEMETRY_FMT)  # 60

MOTION_FMT = "<ffffff6hffffff"
MOTION_SIZE = struct.calcsize(MOTION_FMT)  # 60

# Full per-car LapData struct (57 bytes). Leading fields decoded; trailing
# fields after penalties are present in the format only to fix the stride.
LAP_DATA_FMT = "<IIHBHBHBHBfffBBBBBBBBBBBBBBBHHBfB"
LAP_DATA_SIZE = struct.calcsize(LAP_DATA_FMT)  # 57

CAR_STATUS_FMT = "<BBBBBfffHHBBHBBBbfffBfffB"
CAR_STATUS_SIZE = struct.calcsize(CAR_STATUS_FMT)  # 55

# MotionEx is player-car ONLY (the game never sends it for AI cars). Body is
# 61 floats. We only need a few; unpack them all and index.
MOTION_EX_FMT = "<61f"
MOTION_EX_SIZE = struct.calcsize(MOTION_EX_FMT)  # 244

# Session: only the leading fixed fields (before the variable marshal-zone /
# weather-forecast arrays). weather, trackTemp, airTemp, totalLaps,
# trackLength, sessionType, trackId, formula.
SESSION_HEAD_FMT = "<BbbBHBbB"

NUM_CARS = 22

PID_MOTION = 0
PID_SESSION = 1
PID_LAP_DATA = 2
PID_CAR_TELEMETRY = 6
PID_CAR_STATUS = 7
PID_MOTION_EX = 13

# Lockup: a wheel turning meaningfully slower than the car's ground speed
# while braking. wheelSlipRatio is negative under braking; below this we
# call it locked. (Tunable.)
LOCKUP_SLIP_THRESHOLD = -0.20


# ---------------------------------------------------------------------------
# Decoders.
# Per-car decoders take a car index; each returns a plain dict for that car.
# ---------------------------------------------------------------------------

def decode_header(data):
    h = struct.unpack_from(HEADER_FMT, data, 0)
    return {"packet_id": h[5], "player_idx": h[10]}


def decode_car_telemetry(data, idx):
    off = HEADER_SIZE + idx * CAR_TELEMETRY_SIZE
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


def decode_lap_data(data, idx):
    off = HEADER_SIZE + idx * LAP_DATA_SIZE
    f = struct.unpack_from(LAP_DATA_FMT, data, off)
    # Indices follow LAP_DATA_FMT exactly:
    # 0 lastLap, 1 currentLap, 2 s1ms,3 s1min, 4 s2ms,5 s2min,
    # 6 deltaFrontMs,7 deltaFrontMin, 8 deltaLeaderMs,9 deltaLeaderMin,
    # 10 lapDistance, 11 totalDistance, 12 safetyCarDelta,
    # 13 carPosition, 14 currentLapNum, 15 pitStatus, 16 numPitStops,
    # 17 sector, 18 currentLapInvalid, 19 penalties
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


def decode_motion(data, idx):
    off = HEADER_SIZE + idx * MOTION_SIZE
    f = struct.unpack_from(MOTION_FMT, data, off)
    return {
        "worldPositionX": f[0],
        "worldPositionZ": f[2],
        "yaw": f[15],
        "gForceLateral": round(f[12], 2),
        "gForceLongitudinal": round(f[13], 2),
    }


def decode_car_status(data, idx):
    off = HEADER_SIZE + idx * CAR_STATUS_SIZE
    f = struct.unpack_from(CAR_STATUS_FMT, data, off)
    # 0 tc,1 abs,2 fuelMix,3 frontBrakeBias,4 pitLimiter,
    # 5 fuelInTank,6 fuelCapacity,7 fuelRemainingLaps,8 maxRPM,9 idleRPM,
    # 10 maxGears,11 drsAllowed,12 drsActivationDist,
    # 13 actualTyreCompound,14 visualTyreCompound,15 tyresAgeLaps,
    # 16 fiaFlags, 17 enginePowerICE,18 enginePowerMGUK,19 ersStoreEnergy,
    # 20 ersDeployMode, 21 ersHarvestMGUK,22 ersHarvestMGUH,23 ersDeployed,
    # 24 networkPaused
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


def decode_motion_ex(data):
    """Player car only. Returns slip/wheel-speed data + per-wheel lockup flags."""
    f = struct.unpack_from(MOTION_EX_FMT, data, HEADER_SIZE)
    wheel_speed = list(f[12:16])      # m/s, RL RR FL FR
    slip_ratio = [round(x, 3) for x in f[16:20]]
    return {
        "wheelSpeed": [round(x, 2) for x in wheel_speed],
        "wheelSlipRatio": slip_ratio,
    }


def decode_session(data):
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


def compute_lockups(slip_ratio, brake):
    """Per-wheel lockup flags: locked if slip strongly negative while braking."""
    braking = brake > 0.05
    return [bool(braking and sr < LOCKUP_SLIP_THRESHOLD) for sr in slip_ratio]


# ---------------------------------------------------------------------------
# Shared latest-state snapshot
# ---------------------------------------------------------------------------

class State:
    """Most-recent decoded values for the PLAYER car, merged across packet
    types. This is what the live dashboard consumes over the WebSocket."""

    def __init__(self):
        self.data = {
            "speed": 0, "throttle": 0.0, "steer": 0.0, "brake": 0.0,
            "gear": 0, "rpm": 0, "drs": 0, "revLightsPercent": 0,
            "brakeTemps": [0, 0, 0, 0],
            "tyreSurfaceTemps": [0, 0, 0, 0],
            "tyreInnerTemps": [0, 0, 0, 0],
            "tyrePressures": [0, 0, 0, 0],
            "engineTemp": 0,
            "lastLapTimeMS": 0, "currentLapTimeMS": 0,
            "sector1TimeMS": 0, "sector2TimeMS": 0,
            # Most recent COMPLETED lap's three sector times (derived).
            "lastLapSector1MS": 0, "lastLapSector2MS": 0, "lastLapSector3MS": 0,
            "lastLapSectorColors": ["none", "none", "none"],
            "sessionBestSectors": [0, 0, 0],
            "savedNotice": None,   # {file, rows, reason, at} after a save
            "deltaToCarInFrontMS": 0, "deltaToRaceLeaderMS": 0,
            "lapDistance": 0.0, "totalDistance": 0.0,
            "carPosition": 0, "currentLapNum": 0, "pitStatus": 0,
            "sector": 0, "currentLapInvalid": 0, "penalties": 0,
            "worldPositionX": 0.0, "worldPositionZ": 0.0, "yaw": 0.0,
            "gForceLateral": 0.0, "gForceLongitudinal": 0.0,
            # MotionEx (player only): slip + lockup
            "wheelSpeed": [0, 0, 0, 0],
            "wheelSlipRatio": [0, 0, 0, 0],
            "lockups": [False, False, False, False],
            # CarStatus
            "frontBrakeBias": 0, "fuelInTank": 0.0, "fuelRemainingLaps": 0.0,
            "actualTyreCompound": 0, "visualTyreCompound": 0,
            "tyresAgeLaps": 0, "ersStoreEnergy": 0.0, "ersDeployMode": 0,
            "connected": False,
        }

    def update(self, partial_dict):
        self.data.update(partial_dict)
        self.data["connected"] = True


class AllCars:
    """Most-recent decoded values for ALL 22 cars, merged across packet types.
    This is what the logger persists, so AI cars can serve as reference laps.

    Each car is a dict; MotionEx fields are only ever populated for the player
    car (the game does not send MotionEx for AI cars)."""

    def __init__(self):
        self.cars = [dict() for _ in range(NUM_CARS)]
        self.session = {}
        self.player_idx = 0

    def update_car(self, idx, partial_dict):
        self.cars[idx].update(partial_dict)


state = State()
allcars = AllCars()
clients = set()

# Set by main() — a callable(frame_dict) the logger registers, or None.
log_frame = None
# Set by main() — the SessionLogger instance, or None if logging is disabled.
session_logger = None


def save_current_session(reason):
    """Finalize the in-progress session log (manual button or auto-detected
    end). Publishes a short-lived confirmation the dashboard can show, and
    resets per-session sector bests so purple/yellow restart next session."""
    if session_logger is None:
        return
    result = session_logger.finalize_session(reason=reason)
    if result:
        state.data["savedNotice"] = {
            "file": result["file"], "rows": result["rows"],
            "reason": reason, "at": time.time(),
        }
        reset_sector_state()


# ---------------------------------------------------------------------------
# Sector 3 derivation + purple/green/yellow coloring.
#
# LapData gives S1 and S2 directly but never an explicit S3 — S3 only exists
# once a lap finishes. We capture S1/S2 of the lap in progress (they reset on
# the next lap), then when the lap number rolls over we derive that lap's
# S3 = lastLapTime - (S1 + S2).
#
# Coloring (standard sim-racing convention), computed per completed lap:
#   purple = fastest that sector has been all session (overall best)
#   green  = a new personal best for that sector, but not the overall best
#   yellow = slower than your personal best for that sector
# Since live and replay both flow through this function, coloring is identical
# in both modes.
# ---------------------------------------------------------------------------

_sector_tracker = {"lap": None, "s1": 0, "s2": 0}

# Running session bests for each sector (ms). Same value serves as both the
# overall-best (purple) and personal-best (green) reference because this is a
# single-driver session — first time a sector is beaten it's purple, a later
# matching-but-not-beating time is yellow.
_sector_best = {1: None, 2: None, 3: None}


def reset_sector_state():
    """Clear sector tracking + bests. Called when a fresh session/replay starts."""
    _sector_tracker.update({"lap": None, "s1": 0, "s2": 0})
    _sector_best.update({1: None, 2: None, 3: None})


def _color_for(sector_num, time_ms):
    """Classify a completed sector time and update the running best."""
    if time_ms <= 0:
        return "none"
    best = _sector_best[sector_num]
    if best is None or time_ms < best:
        _sector_best[sector_num] = time_ms
        return "purple"          # new fastest of the session
    return "yellow"              # slower than your best


def update_sector3(car):
    lap = car.get("currentLapNum", 0)
    s1 = car.get("sector1TimeMS", 0)
    s2 = car.get("sector2TimeMS", 0)

    prev = _sector_tracker["lap"]
    if prev is not None and lap != prev:
        # Lap just completed. Use the S1/S2 captured for the lap that ended
        # and the freshly-set lastLapTime to back out S3.
        last_lap = car.get("lastLapTimeMS", 0)
        p1, p2 = _sector_tracker["s1"], _sector_tracker["s2"]
        s3 = last_lap - p1 - p2
        if last_lap > 0 and 0 < s3 < last_lap:
            state.data["lastLapSector1MS"] = p1
            state.data["lastLapSector2MS"] = p2
            state.data["lastLapSector3MS"] = s3
            # Classify against session bests (order matters: updates the best).
            state.data["lastLapSectorColors"] = [
                _color_for(1, p1),
                _color_for(2, p2),
                _color_for(3, s3),
            ]
            state.data["sessionBestSectors"] = [
                _sector_best[1] or 0, _sector_best[2] or 0, _sector_best[3] or 0,
            ]

    # Track the latest non-zero sector times for the current lap.
    if lap == prev:
        if s1:
            _sector_tracker["s1"] = s1
        if s2:
            _sector_tracker["s2"] = s2
    else:
        # New lap: seed with whatever's set so far (usually 0).
        _sector_tracker["s1"] = s1
        _sector_tracker["s2"] = s2
        _sector_tracker["lap"] = lap


# ---------------------------------------------------------------------------
# UDP receive loop (runs in a thread; asyncio loop pushes to clients)
# ---------------------------------------------------------------------------

# Per-car decoders that produce one dict per car index.
PER_CAR_DECODERS = {
    PID_MOTION: decode_motion,
    PID_LAP_DATA: decode_lap_data,
    PID_CAR_TELEMETRY: decode_car_telemetry,
    PID_CAR_STATUS: decode_car_status,
}


def udp_loop():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((UDP_HOST, UDP_PORT))
    print(f"[udp]   listening on {UDP_HOST}:{UDP_PORT}")
    while True:
        data, _ = s.recvfrom(2048)
        if len(data) < HEADER_SIZE:
            continue
        try:
            h = decode_header(data)
            pid, player = h["packet_id"], h["player_idx"]
            if player >= NUM_CARS:
                continue
            allcars.player_idx = player

            if pid in PER_CAR_DECODERS:
                # Decode every car, populate the all-cars store; mirror the
                # player's slice into the dashboard state.
                dec = PER_CAR_DECODERS[pid]
                for idx in range(NUM_CARS):
                    car = dec(data, idx)
                    allcars.update_car(idx, car)
                    if idx == player:
                        state.update(car)
                        if pid == PID_LAP_DATA:
                            update_sector3(car)

            elif pid == PID_MOTION_EX:
                # Player car only.
                mx = decode_motion_ex(data)
                allcars.update_car(player, mx)
                state.update(mx)
                # Lockups need brake, which lives in CarTelemetry state.
                locks = compute_lockups(mx["wheelSlipRatio"],
                                        state.data.get("brake", 0.0))
                state.data["lockups"] = locks
                allcars.update_car(player, {"lockups": locks})

            elif pid == PID_SESSION:
                sess = decode_session(data)
                allcars.session = sess
                state.update(sess)

            else:
                continue  # packet type we don't track

            # Hand a per-car frame to the logger on every LapData packet
            # (it carries lapDistance + lap number, the logging keys).
            if pid == PID_LAP_DATA and log_frame is not None:
                log_frame(allcars)

        except struct.error:
            continue  # malformed / unexpected size — skip


# ---------------------------------------------------------------------------
# WebSocket: register clients, broadcast snapshots at a fixed rate
# ---------------------------------------------------------------------------

async def ws_handler(websocket):
    clients.add(websocket)
    print(f"[ws]    client connected ({len(clients)} total)")
    try:
        # Read control commands from the dashboard (e.g. the Save button).
        async for message in websocket:
            try:
                cmd = json.loads(message)
            except (ValueError, TypeError):
                continue
            if cmd.get("cmd") == "save":
                save_current_session(reason="manual")
    finally:
        clients.discard(websocket)
        print(f"[ws]    client disconnected ({len(clients)} total)")


async def broadcaster():
    """Push the latest state to all clients ~30x/sec, and auto-save a session
    when a time trial ends (telemetry goes idle after real activity)."""
    last_seen_dist = None
    stale_count = 0
    had_activity = False        # did this session ever receive live telemetry?
    autosaved = False           # already auto-saved for the current idle stretch?
    IDLE_TICKS = 30 * 8         # ~8s of no movement/data => session ended

    while True:
        await asyncio.sleep(1 / 30)
        d = state.data["totalDistance"]
        if d == last_seen_dist:
            stale_count += 1
            if stale_count > 60:  # ~2s of no movement-or-data
                state.data["connected"] = False
            # Auto-save once: we had real telemetry, then it went idle long
            # enough to mean the player left the track / exited to menus.
            if had_activity and not autosaved and stale_count > IDLE_TICKS:
                save_current_session(reason="auto")
                autosaved = True
                had_activity = False  # fresh session started inside the logger
        else:
            stale_count = 0
            had_activity = True
            autosaved = False         # movement resumed; arm auto-save again
        last_seen_dist = d

        if not clients:
            continue
        msg = json.dumps(state.data)
        dead = set()
        for c in clients:
            try:
                await c.send(msg)
            except Exception:
                dead.add(c)
        clients.difference_update(dead)


# ---------------------------------------------------------------------------
# Static file server (serves the static/ dir)
# ---------------------------------------------------------------------------

def serve_http():
    from review_api import ReviewHandler
    static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
    handler = partial(ReviewHandler, directory=static_dir)
    ThreadingHTTPServer.allow_reuse_address = True
    httpd = ThreadingHTTPServer(("0.0.0.0", HTTP_PORT), handler)
    print(f"[http]  dashboard at http://localhost:{HTTP_PORT}")
    print(f"[http]  lap review at http://localhost:{HTTP_PORT}/review.html")
    httpd.serve_forever()


# ---------------------------------------------------------------------------
# Startup cleanup: kill any previous instance still holding our ports.
# Targets only processes bound to OUR ports (not unrelated Python), and
# never ourselves. Solves "Address already in use" from a detached run.
# ---------------------------------------------------------------------------

def kill_previous_instance():
    ports = {UDP_PORT, WS_PORT, HTTP_PORT}
    my_pid = os.getpid()
    pids = set()
    for port in ports:
        try:
            out = subprocess.run(
                ["lsof", "-ti", f":{port}"],
                capture_output=True, text=True, timeout=5,
            ).stdout
        except (FileNotFoundError, subprocess.TimeoutExpired):
            return  # no lsof (or it hung) — nothing we can do, just proceed
        for line in out.split():
            try:
                pid = int(line)
            except ValueError:
                continue
            if pid != my_pid:
                pids.add(pid)

    for pid in pids:
        print(f"[init]  killing stale process on our ports (pid {pid})")
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            continue
    if pids:
        time.sleep(1.0)  # let the OS release the sockets
        for pid in pids:  # escalate if any ignored SIGTERM
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def main():
    global log_frame, session_logger
    # Logging is on by default; disable with LOG=0 for a dashboard-only run.
    if os.environ.get("LOG", "1") != "0":
        from logger import SessionLogger
        session_logger = SessionLogger()
        log_frame = session_logger.on_frame

    threading.Thread(target=udp_loop, daemon=True).start()
    threading.Thread(target=serve_http, daemon=True).start()
    print(f"[ws]    websocket on ws://localhost:{WS_PORT}")
    try:
        async with websockets.serve(ws_handler, "0.0.0.0", WS_PORT):
            await broadcaster()
    finally:
        if session_logger is not None:
            session_logger.close()


if __name__ == "__main__":
    kill_previous_instance()
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nbye")
