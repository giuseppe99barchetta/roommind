"""Heating rate learned per heat source: radiators and AC (P1).

The room's EKF learns one blended heating rate ``beta_h``. A room heated by radiators and
an AC needs to know each source's rate apart: a radiator behind a door can barely move
the room while the AC heats it well. ``SourceResponse`` keeps a small linear Kalman filter
over ``b = [b_rad, b_ac]`` next to the EKF, which it never changes.

Each segment of heating batches with one settled source mix is one observation. The idle
prediction from the segment's first *measured* temperature (the EKF's alpha, solar and
occupancy gains) is subtracted from its last measured temperature; the rest is the heat the
sources added:

    e = g * (b_rad * pf_rad + b_ac * pf_ac) + noise,   g = (1 - exp(-alpha*t)) / alpha

So the estimate is the rise net of the idle drift: the source's response as the room feels
it, not a COP.
Batches with both sources only teach their sum; the covariance shows what is still open.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from ..const import (
    SOURCE_RESPONSE_DISTURBANCE_VAR,
    SOURCE_RESPONSE_EXCLUSIVE_MAX,
    SOURCE_RESPONSE_EXCLUSIVE_MIN,
    SOURCE_RESPONSE_MIN_SAMPLES,
    SOURCE_RESPONSE_SEED_VAR,
    SOURCE_RESPONSE_SEGMENT_MINUTES,
    SOURCE_RESPONSE_SETTLE_MINUTES,
    SOURCE_RESPONSE_STD_ABS,
    SOURCE_RESPONSE_STD_REL,
)

RADIATORS = 0
AC = 1
SOURCES = ("radiators", "ac")

STATUS_OK = "ok"
STATUS_LEARNING = "learning"
STATUS_NO_DATA = "no_data"


@dataclass
class _Segment:
    """A run of batches with one settled mix: its idle prediction and its gain so far."""

    T_idle: float
    T_end: float
    gain: float = 0.0
    minutes: float = 0.0
    batches: int = 0


@dataclass(frozen=True)
class SourceEstimate:
    """One source's learned rate (degC/h at full output), its std and evidence."""

    rate: float
    std: float
    samples: int
    status: str


class SourceResponse:
    """Per-source heating rates, learned beside the room's EKF."""

    def __init__(self, seed: float, seed_var: float, *, rate_min: float, rate_max: float, q_drift: float) -> None:
        self._rate_min = rate_min
        self._rate_max = rate_max
        self._q_drift = q_drift
        self.b: list[float] = [seed, seed]
        self.P: list[list[float]] = [[seed_var, 0.0], [0.0, seed_var]]
        self.n: list[int] = [0, 0]
        self.n_mixed = 0
        # The source mix of the batches so far and how long it has held (not persisted)
        self._mix: tuple[float, float] | None = None
        self._mix_minutes = 0.0
        self._segment: _Segment | None = None

    @classmethod
    def seeded(cls, beta_h: float, beta_h_var: float, **bounds: float) -> SourceResponse:
        """Both sources start at the blended rate, each with its own wide uncertainty."""
        return cls(beta_h, max(beta_h_var, 0.0) + SOURCE_RESPONSE_SEED_VAR, **bounds)

    def reseed(self, source: int, beta_h: float, beta_h_var: float) -> None:
        """Forget one source: back to the blended rate, wide and uncorrelated."""
        self.b[source] = beta_h
        self.P[source][source] = max(beta_h_var, 0.0) + SOURCE_RESPONSE_SEED_VAR
        self.P[0][1] = self.P[1][0] = 0.0
        self.n[source] = 0
        self.break_mix()

    def break_mix(self) -> None:
        """A gap, an idle or open-window step, or a resync: the next mix starts over."""
        self._mix = None
        self._mix_minutes = 0.0
        self._segment = None

    def observe(
        self,
        *,
        T0: float,
        T_meas: float,
        alpha: float,
        u_other: float,
        T_out: float,
        dt_minutes: float,
        pf_rad: float,
        pf_ac: float,
        sensor_var: float,
    ) -> bool:
        """One heating batch from measured ``T0`` to ``T_meas``; True when a segment was learned.

        Batches of a settled mix are chained into one segment of SOURCE_RESPONSE_SEGMENT_MINUTES:
        its rise over the idle prediction is one observation, with the sensor noise of its two
        ends only. Batch by batch, the shared noise of neighbouring readings would be counted
        as new evidence every 3 minutes.
        """
        mix = (round(pf_rad, 1), round(pf_ac, 1))
        settled = self._mix == mix and self._mix_minutes >= SOURCE_RESPONSE_SETTLE_MINUTES
        if self._mix != mix:
            self._mix, self._mix_minutes, self._segment = mix, 0.0, None
        self._mix_minutes += dt_minutes
        if not settled or (pf_rad <= 0 and pf_ac <= 0):
            return False
        dt_h = dt_minutes / 60.0
        decay = math.exp(-alpha * dt_h)
        gain = dt_h if alpha < 0.01 else (1.0 - decay) / alpha
        if self._segment is None or abs(self._segment.T_end - T0) > 1e-9:
            # A new segment, or the chain broke (a reading went unseen)
            self._segment = _Segment(T_idle=T0, T_end=T0)
        seg = self._segment
        T_eq = T_out + u_other / alpha if alpha >= 0.01 else None
        seg.T_idle = (
            seg.T_idle + dt_h * (u_other - alpha * (seg.T_idle - T_out))
            if T_eq is None
            else (T_eq + (seg.T_idle - T_eq) * decay)
        )
        seg.gain = seg.gain * decay + gain
        seg.minutes += dt_minutes
        seg.batches += 1
        seg.T_end = T_meas
        if seg.minutes < SOURCE_RESPONSE_SEGMENT_MINUTES:
            return False
        self._segment = _Segment(T_idle=T_meas, T_end=T_meas)
        self._learn(
            T_meas - seg.T_idle,
            (seg.gain * pf_rad, seg.gain * pf_ac),
            2 * sensor_var + SOURCE_RESPONSE_DISTURBANCE_VAR * seg.batches,
            pf_rad,
            pf_ac,
            seg.batches,
        )
        return True

    def _learn(
        self, innovation: float, h: tuple[float, float], noise_var: float, pf_rad: float, pf_ac: float, batches: int
    ) -> None:
        # Drift only on the source that ran, for the time the segment covered
        for i, pf in enumerate((pf_rad, pf_ac)):
            if pf > 0:
                self.P[i][i] += self._q_drift * batches
        ph = (self.P[0][0] * h[0] + self.P[0][1] * h[1], self.P[1][0] * h[0] + self.P[1][1] * h[1])
        s = h[0] * ph[0] + h[1] * ph[1] + noise_var
        k = (ph[0] / s, ph[1] / s)
        y = innovation - (h[0] * self.b[0] + h[1] * self.b[1])
        self.b = [min(max(self.b[i] + k[i] * y, self._rate_min), self._rate_max) for i in range(2)]
        p00 = self.P[0][0] - k[0] * ph[0]
        p01 = self.P[0][1] - k[0] * ph[1]
        p11 = self.P[1][1] - k[1] * ph[1]
        self.P = _psd(p00, p01, p11)
        if pf_rad >= SOURCE_RESPONSE_EXCLUSIVE_MIN and pf_ac <= SOURCE_RESPONSE_EXCLUSIVE_MAX:
            self.n[RADIATORS] += batches
        elif pf_ac >= SOURCE_RESPONSE_EXCLUSIVE_MIN and pf_rad <= SOURCE_RESPONSE_EXCLUSIVE_MAX:
            self.n[AC] += batches
        else:
            self.n_mixed += batches

    def estimate(self, source: int) -> SourceEstimate:
        rate = self.b[source]
        std = math.sqrt(max(self.P[source][source], 0.0))
        samples = self.n[source]
        if samples >= SOURCE_RESPONSE_MIN_SAMPLES and std <= max(
            SOURCE_RESPONSE_STD_ABS, SOURCE_RESPONSE_STD_REL * rate
        ):
            status = STATUS_OK
        elif samples > 0 or self.n_mixed > 0:
            status = STATUS_LEARNING
        else:
            status = STATUS_NO_DATA
        return SourceEstimate(rate, std, samples, status)

    def to_dict(self) -> dict:
        return {"b": list(self.b), "P": [list(row) for row in self.P], "n": list(self.n), "n_mixed": self.n_mixed}

    @classmethod
    def from_dict(cls, data: object, **bounds: float) -> SourceResponse | None:
        """None for anything malformed: the caller seeds afresh."""
        if not isinstance(data, dict):
            return None
        try:
            b = [float(v) for v in data["b"]]
            P = [[float(v) for v in row] for row in data["P"]]
            n = [int(v) for v in data["n"]]
            n_mixed = int(data.get("n_mixed", 0) or 0)
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
        if len(b) != 2 or len(n) != 2 or len(P) != 2 or any(len(row) != 2 for row in P):
            return None
        if not all(math.isfinite(v) for v in [*b, *P[0], *P[1]]):
            return None
        learner = cls(b[0], 1.0, **bounds)
        learner.b = [min(max(v, learner._rate_min), learner._rate_max) for v in b]
        learner.P = _psd(P[0][0], P[0][1], P[1][1])
        learner.n = [max(0, v) for v in n]
        learner.n_mixed = max(0, n_mixed)
        return learner


def _psd(p00: float, p01: float, p11: float) -> list[list[float]]:
    """A symmetric covariance kept positive (semi)definite despite rounding and floors."""
    p00, p11 = max(p00, 1e-9), max(p11, 1e-9)
    bound = math.sqrt(p00 * p11) * 0.999
    p01 = min(max(p01, -bound), bound)
    return [[p00, p01], [p01, p11]]
