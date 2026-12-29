"""Plays a recorded session through the live dashboard."""

import asyncio

import pandas as pd

from . import recordings, web
from .app import until_stopped
from .live import LiveFeed, LiveState

WHEELS = ("RL", "RR", "FL", "FR")
# Recorded one column per wheel; the dashboard wants a list of four.
WHEEL_GROUPS = {
    "tyreSurfaceTemps": "tyreSurfTemp", "tyreInnerTemps": "tyreInnerTemp",
    "tyrePressures": "tyrePressure", "brakeTemps": "brakeTemp",
    "wheelSpeed": "wheelSpeed", "wheelSlipRatio": "wheelSlip", "lockups": "lockup",
}


def _plain(value):
    """A normal Python value the dashboard message can hold."""
    return value.item() if hasattr(value, "item") else value


def row_to_values(row, fields):
    """One recorded row as dashboard values. Empty cells are left out."""
    values = {f: _plain(row[f]) for f in fields if f in row and pd.notna(row[f])}
    for field, column in WHEEL_GROUPS.items():
        cells = [row.get(f"{column}_{w}") for w in WHEELS]
        values[field] = [_plain(c) if pd.notna(c) else 0 for c in cells]
    return values


class Playback:
    def __init__(self, player, state):
        self.rows = player
        self.state = state
        self.times = (player["sessionTime"] - player["sessionTime"].iloc[0]).tolist()
        self.length = self.times[-1]
        self.fields = [f for f in state.snapshot() if f not in WHEEL_GROUPS]
        self.index = 0
        self.playing = True
        self.speed = 1.0

    def on_command(self, command):
        name, value = command.get("cmd"), command.get("value")
        if name == "play":
            self.playing = True
        elif name == "pause":
            self.playing = False
        elif name == "speed":
            self.speed = max(float(value or 1.0), 0.01)
        elif name == "seek":
            target = float(value or 0.0) * self.length
            self.index = min(range(len(self.times)), key=lambda i: abs(self.times[i] - target))
            self.state.reset_sectors()

    def show(self):
        """Put the current row on the dashboard."""
        i = min(self.index, len(self.times) - 1)
        self.state.update(row_to_values(self.rows.iloc[i], self.fields))
        self.state.set(replay={
            "playing": self.playing, "speed": self.speed,
            "index": self.index, "total": len(self.times),
            "fraction": self.times[i] / (self.length or 1),
            "totalDuration": self.length,
        })

    async def run(self):
        while True:
            self.show()
            if not self.playing or self.index >= len(self.times):
                await asyncio.sleep(0.05)
                continue
            here, self.index = self.times[self.index], self.index + 1
            wait = 0.1
            if self.index < len(self.times):
                wait = min(max(self.times[self.index] - here, 0.0), 1.0) / self.speed
            await asyncio.sleep(wait)


async def run(path, ws_port, http_port):
    player = recordings.load_player(path)
    if player.empty:
        raise SystemExit(f"No rows for your car in {path}")
    state = LiveState()
    playback = Playback(player, state)
    print(f"[replay] {path.name}: {len(player)} rows, {playback.length:.0f} seconds")
    web.serve(http_port, path.parent)
    await until_stopped(LiveFeed(state, ws_port, playback.on_command).run(), playback.run())
