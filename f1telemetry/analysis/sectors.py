"""Work out sector times and their colours as laps are completed.

The game sends sectors 1 and 2 but never sector 3, so sector 3 is the finished
lap time minus the other two. Purple is the fastest that sector has been this
session, yellow is slower. Green stays free for comparing against past sessions.
"""

NO_LAP = {
    "lastLapSector1MS": 0, "lastLapSector2MS": 0, "lastLapSector3MS": 0,
    "lastLapSectorColors": ["none"] * 3,
    "sessionBestSectors": [0] * 3,
}


class SectorTracker:
    def __init__(self):
        self.reset()

    def reset(self):
        """Start fresh, as at the beginning of a session or replay."""
        self._lap = None
        self._s1 = self._s2 = 0
        self._finished = {}         # lap number -> its sector fields

    def update(self, car):
        """Take the car's latest values. Returns the last finished lap's sector
        fields when that lap changes, otherwise None."""
        lap = car.get("currentLapNum", 0)
        s1 = car.get("sector1TimeMS", 0)
        s2 = car.get("sector2TimeMS", 0)

        if lap == self._lap:
            # The game clears these at the line, so remember the last real value.
            self._s1 = s1 or self._s1
            self._s2 = s2 or self._s2
            return None

        changed = None
        if self._lap is not None and lap < self._lap:
            # A flashback over the line, so those laps and their best sectors are gone.
            self._finished = {n: f for n, f in self._finished.items() if n < lap}
            changed = self._last()
        elif self._lap is not None:
            changed = self._finish(car.get("lastLapTimeMS", 0), self._s1, self._s2)
        self._lap, self._s1, self._s2 = lap, s1, s2
        return changed

    def _last(self):
        return self._finished[max(self._finished)] if self._finished else NO_LAP

    def _finish(self, lap_ms, s1, s2):
        s3 = lap_ms - s1 - s2
        if lap_ms <= 0 or not 0 < s3 < lap_ms:
            return None
        best, colours = list(self._last()["sessionBestSectors"]), []
        for i, ms in enumerate((s1, s2, s3)):
            if ms <= 0:
                colours.append("none")
            elif not best[i] or ms < best[i]:
                best[i] = ms
                colours.append("purple")
            else:
                colours.append("yellow")
        self._finished[self._lap] = {
            "lastLapSector1MS": s1, "lastLapSector2MS": s2, "lastLapSector3MS": s3,
            "lastLapSectorColors": colours,
            "sessionBestSectors": best,
        }
        return self._last()
