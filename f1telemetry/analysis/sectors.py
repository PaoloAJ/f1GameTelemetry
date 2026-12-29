"""Work out sector times and their colours as laps are completed.

The game sends sectors 1 and 2 but never sector 3, so sector 3 is the finished
lap time minus the other two. Purple is the fastest that sector has been this
session, yellow is slower. Green stays free for comparing against past sessions.
"""


class SectorTracker:
    def __init__(self):
        self.reset()

    def reset(self):
        """Start fresh, as at the beginning of a session or replay."""
        self._lap = None
        self._s1 = self._s2 = 0
        self._best = [None, None, None]

    def update(self, car):
        """Take the car's latest values. Returns the finished lap's sector fields
        when a lap completes, otherwise None."""
        lap = car.get("currentLapNum", 0)
        s1 = car.get("sector1TimeMS", 0)
        s2 = car.get("sector2TimeMS", 0)

        if lap == self._lap:
            # The game clears these at the line, so remember the last real value.
            self._s1 = s1 or self._s1
            self._s2 = s2 or self._s2
            return None

        done = None
        if self._lap is not None:
            done = self._finish(car.get("lastLapTimeMS", 0), self._s1, self._s2)
        self._lap, self._s1, self._s2 = lap, s1, s2
        return done

    def _finish(self, lap_ms, s1, s2):
        s3 = lap_ms - s1 - s2
        if lap_ms <= 0 or not 0 < s3 < lap_ms:
            return None
        return {
            "lastLapSector1MS": s1,
            "lastLapSector2MS": s2,
            "lastLapSector3MS": s3,
            "lastLapSectorColors": [self._colour(i, t) for i, t in enumerate((s1, s2, s3))],
            "sessionBestSectors": [b or 0 for b in self._best],
        }

    def _colour(self, i, ms):
        if ms <= 0:
            return "none"
        if self._best[i] is None or ms < self._best[i]:
            self._best[i] = ms
            return "purple"
        return "yellow"
