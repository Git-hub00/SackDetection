"""The single time base (FR-704, FS-504, DR-104).

All modules stamp events with this clock; camera-reported timestamps are
recorded but never used for ordering. The ``Clock`` protocol exists so the
counting FSM and session FSM are pure functions of an injected clock —
tests script time instead of sleeping.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Protocol


class Clock(Protocol):
    def now_ts(self) -> float:
        """Seconds since epoch (system clock, NTP-disciplined on the host)."""
        ...


class SystemClock:
    def now_ts(self) -> float:
        return time.time()


class FakeClock:
    """Test clock: starts at t0 and only moves when told to."""

    def __init__(self, t0: float = 0.0) -> None:
        self._t = t0

    def now_ts(self) -> float:
        return self._t

    def advance(self, seconds: float) -> None:
        self._t += seconds


def utc_from_ts(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=UTC)
