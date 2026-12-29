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

from f1telemetry import packets
from f1telemetry.analysis.laps import compute_lockups
from f1telemetry.analysis.sectors import SectorTracker

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

UDP_HOST = "0.0.0.0"
UDP_PORT = 20777          # match the in-game UDP Port
WS_PORT = 8765            # browser connects here
HTTP_PORT = 8000          # serves static/index.html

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
        self.cars = [dict() for _ in range(packets.NUM_CARS)]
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


_sectors = SectorTracker()


def reset_sector_state():
    """Clear sector tracking + bests. Called when a fresh session/replay starts."""
    _sectors.reset()


def update_sector3(car):
    state.data.update(_sectors.update(car) or {})


# ---------------------------------------------------------------------------
# UDP receive loop (runs in a thread; asyncio loop pushes to clients)
# ---------------------------------------------------------------------------

def udp_loop():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((UDP_HOST, UDP_PORT))
    print(f"[udp]   listening on {UDP_HOST}:{UDP_PORT}")
    while True:
        data, _ = s.recvfrom(2048)
        try:
            packet = packets.decode(data)
        except struct.error:
            continue  # malformed / unexpected size — skip
        if packet is None or packet.header.player_idx >= packets.NUM_CARS:
            continue
        pid, player = packet.header.packet_id, packet.header.player_idx
        allcars.player_idx = player

        if packet.cars:
            for idx, car in enumerate(packet.cars):
                allcars.update_car(idx, car)
            state.update(packet.cars[player])
            if pid == packets.PID_LAP_DATA:
                update_sector3(packet.cars[player])
        elif packet.player:
            locks = compute_lockups(packet.player["wheelSlipRatio"],
                                    state.data.get("brake", 0.0))
            state.update({**packet.player, "lockups": locks})
            allcars.update_car(player, {**packet.player, "lockups": locks})
        elif packet.session:
            allcars.session = packet.session
            state.update(packet.session)

        # Hand a per-car frame to the logger on every LapData packet
        # (it carries lapDistance + lap number, the logging keys).
        if pid == packets.PID_LAP_DATA and log_frame is not None:
            log_frame(allcars)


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
