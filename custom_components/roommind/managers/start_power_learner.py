"""Learn what an AC really draws from the house meter when it starts on its own.

The AC's own power reading can be far off: three units estimated at 2 kW together
drew about 3.5 kW on the meter. A start is measured only when no other AC runs or
starts, as the rise from the last meter reading before it to the highest reading in
the next minutes. Another appliance switched on meanwhile makes it too high, which is
the safe side for a reservation.

A start that joins an outdoor unit already running steadily draws much less; those rises
are kept apart, as "<room>:join", and spoiled if a running peer stops before the end.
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
        # key -> [start time, baseline, peak, spoiled]
        self._open: dict[str, list[Any]] = {}
        # Join windows: the peers whose steady run they were measured against
        self._peers: dict[str, frozenset[str]] = {}
        self.dirty = False

    def started(
        self,
        load: str,
        baseline: float | None,
        now: float,
        *,
        alone: bool,
        join_peers: frozenset[str] | None = None,
    ) -> None:
        """An AC of *load* was switched on. *alone*: no other AC is running.

        *join_peers*: instead of alone, only these settled compressors of its group run.
        """
        # Two starts at once: neither rise belongs to one AC
        overlap = any(now - measurement[0] <= WINDOW_S for measurement in self._open.values())
        self.spoil_open(now)
        if baseline is None:
            return
        if alone:
            self._open[load] = [now, baseline, baseline, overlap]
        elif join_peers:
            key = f"{load}:join"
            self._open[key] = [now, baseline, baseline, overlap]
            self._peers[key] = join_peers

    def spoil_open(self, now: float) -> None:
        """Another start, or a change no window can tell apart: open rises are not learned."""
        for measurement in self._open.values():
            if now - measurement[0] <= WINDOW_S:
                measurement[3] = True

    def peers_running(self, settled: set[str]) -> None:
        """A join window whose peer stopped or lost its running evidence shows the stop as well."""
        for key, peers in self._peers.items():
            if key in self._open and not peers <= settled:
                self._open[key][3] = True

    def reading(self, house_load: float | None, now: float) -> bool:
        """A new meter reading. Returns True when a start was learned."""
        learned = False
        for load, (since, baseline, peak, spoiled) in list(self._open.items()):
            if now - since <= WINDOW_S:
                if house_load is not None:
                    self._open[load][2] = max(peak, house_load)
                continue
            del self._open[load]
            self._peers.pop(load, None)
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
