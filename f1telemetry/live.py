"""What the dashboard is showing right now, and the WebSocket that sends it."""

import asyncio
import json
import threading
import time

from websockets.asyncio.server import broadcast, serve

from .analysis.sectors import SectorTracker

UPDATES_PER_SECOND = 30
STALE_AFTER = 2.0           # seconds without data before showing "waiting for data"


class LiveState:
    """The player's latest values. Safe to use from several threads."""

    def __init__(self):
        self._lock = threading.Lock()
        self._sectors = SectorTracker()
        self._updated = None
        self._data = {
            "speed": 0, "throttle": 0.0, "steer": 0.0, "brake": 0.0,
            "gear": 0, "rpm": 0, "drs": 0, "revLightsPercent": 0,
            "brakeTemps": [0, 0, 0, 0],
            "tyreSurfaceTemps": [0, 0, 0, 0],
            "tyreInnerTemps": [0, 0, 0, 0],
            "tyrePressures": [0, 0, 0, 0],
            "engineTemp": 0,
            "lastLapTimeMS": 0, "currentLapTimeMS": 0,
            "sector1TimeMS": 0, "sector2TimeMS": 0,
            # The last finished lap, worked out by SectorTracker.
            "lastLapSector1MS": 0, "lastLapSector2MS": 0, "lastLapSector3MS": 0,
            "lastLapSectorColors": ["none", "none", "none"],
            "sessionBestSectors": [0, 0, 0],
            "deltaToCarInFrontMS": 0, "deltaToRaceLeaderMS": 0,
            "lapDistance": 0.0, "totalDistance": 0.0,
            "carPosition": 0, "currentLapNum": 0, "pitStatus": 0,
            "sector": 0, "currentLapInvalid": 0, "penalties": 0,
            "worldPositionX": 0.0, "worldPositionZ": 0.0, "yaw": 0.0,
            "gForceLateral": 0.0, "gForceLongitudinal": 0.0,
            "wheelSpeed": [0, 0, 0, 0],
            "wheelSlipRatio": [0, 0, 0, 0],
            "lockups": [False, False, False, False],
            "frontBrakeBias": 0, "fuelInTank": 0.0, "fuelRemainingLaps": 0.0,
            "actualTyreCompound": 0, "visualTyreCompound": 0,
            "tyresAgeLaps": 0, "ersStoreEnergy": 0.0, "ersDeployMode": 0,
            "savedNotice": None,    # {file, rows, reason, at} after a save
            "recording": None,      # {state, file, rows, message} once there is one
            "unfinished": None,     # recordings that could not be saved, in words
            "problem": None,        # why there is no data, if we know
            "replay": None,         # playback position, only during a replay
        }

    def update(self, car, session=None):
        """Take new values for the player's car."""
        with self._lock:
            self._data.update(car)
            self._data.update(session or {})
            if "currentLapNum" in car:
                self._data.update(self._sectors.update(car) or {})
            self._updated = time.monotonic()

    def apply(self, frame):
        self.update(frame.player, frame.session)

    def set(self, **fields):
        with self._lock:
            self._data.update(fields)

    def reset_sectors(self):
        """Forget the best sectors, so colours start fresh."""
        with self._lock:
            self._sectors.reset()

    def snapshot(self):
        with self._lock:
            fresh = (self._updated is not None
                     and time.monotonic() - self._updated < STALE_AFTER)
            return {**self._data, "connected": fresh}


class LiveFeed:
    """Sends the current state to every open dashboard, and takes its commands."""

    def __init__(self, state, port, on_command):
        self._state = state
        self._port = port
        self._on_command = on_command
        self._clients = set()

    async def run(self):
        async with serve(self._client, "0.0.0.0", self._port):
            print(f"[ws]    live feed on ws://localhost:{self._port}")
            while True:
                await asyncio.sleep(1 / UPDATES_PER_SECOND)
                if self._clients:
                    # Never waits, so one stalled phone cannot hold up the rest.
                    broadcast(self._clients, json.dumps(self._state.snapshot()))

    async def _client(self, websocket):
        self._clients.add(websocket)
        print(f"[ws]    dashboard connected ({len(self._clients)} open)")
        try:
            async for message in websocket:
                try:
                    command = json.loads(message)
                except ValueError:
                    continue
                if isinstance(command, dict):
                    self._on_command(command)
        finally:
            self._clients.discard(websocket)
            print(f"[ws]    dashboard disconnected ({len(self._clients)} open)")
