"""Learn what an AC really draws from the house meter when it starts on its own.

The AC's own power reading can be far off: three units estimated at 2 kW together
drew about 3.5 kW on the meter. A start is measured only when no other AC runs or
starts, as the rise from the last meter reading before it to the highest reading in
the next minutes. Another appliance switched on meanwhile makes it too high, which is
the safe side for a reservation.
"""

from __future__ import annotations

from typing import Any

WINDOW_S = 300.0  # The compressor reaches full speed within this time
MIN_RISE_W = 150.0
MAX_RISE_W = 6000.0
KEEP = 10
MIN_SAMPLES = 3


class StartPowerLearner:
    """Per room: the meter rise of its last starts."""

    def __init__(self) -> None:
        self._samples: dict[str, list[float]] = {}
        # load -> [start time, baseline, peak, spoiled]
        self._open: dict[str, list[Any]] = {}
        self.dirty = False

    def started(self, load: str, baseline: float | None, now: float, *, alone: bool) -> None:
        """An AC of *load* was switched on. *alone*: no other AC is running."""
        if baseline is None or not alone:
            return
        for measurement in self._open.values():
            measurement[3] = True  # two starts at once: neither rise belongs to one AC
        self._open[load] = [now, baseline, baseline, bool(self._open)]

    def reading(self, house_load: float | None, now: float) -> bool:
        """A new meter reading. Returns True when a start was learned."""
        learned = False
        for load, (since, baseline, peak, spoiled) in list(self._open.items()):
            if now - since <= WINDOW_S:
                if house_load is not None:
                    self._open[load][2] = max(peak, house_load)
                continue
            del self._open[load]
            rise = peak - baseline
            if not spoiled and MIN_RISE_W <= rise <= MAX_RISE_W:
                self._samples[load] = [*self._samples.get(load, []), round(rise, 1)][-KEEP:]
                learned = self.dirty = True
        return learned

    def estimate(self, load: str) -> float | None:
        """A high value of the learned rises, None before enough starts."""
        samples = sorted(self._samples.get(load, []))
        if len(samples) < MIN_SAMPLES:
            return None
        return samples[int(0.75 * (len(samples) - 1) + 0.5)]

    def get_state(self) -> dict[str, list[float]]:
        return {load: list(samples) for load, samples in self._samples.items() if samples}

    def load_state(self, data: Any) -> None:
        self._samples = {}
        if not isinstance(data, dict):
            return
        for load, samples in data.items():
            if isinstance(load, str) and isinstance(samples, list):
                valid = [float(s) for s in samples if isinstance(s, (int, float)) and MIN_RISE_W <= s <= MAX_RISE_W]
                if valid:
                    self._samples[load] = valid[-KEEP:]
