"""In-memory limits for `POST /ask`, which is public and spends LLM credits on every call.

Counters live in the process: they reset on restart and assume a single instance. Keep a spend limit on the
API account as well.
"""

import math
import os
import threading
import time
from collections import deque
from collections.abc import Callable

PER_MINUTE_ENV = "ATLAS_ASK_PER_MINUTE"
PER_DAY_ENV = "ATLAS_ASK_PER_DAY"
MINUTE = 60.0
DAY = 86400.0


class AskRateLimiter:
    """At most `per_minute` questions per client and `per_day` in total, over sliding windows. 0 = no limit."""

    def __init__(self, per_minute: int = 0, per_day: int = 0, clock: Callable[[], float] = time.monotonic):
        self.per_minute = per_minute
        self.per_day = per_day
        self._clock = clock
        self._lock = threading.Lock()
        self._by_client: dict[str, deque[float]] = {}
        self._all: deque[float] = deque()

    @classmethod
    def from_env(cls) -> "AskRateLimiter":
        return cls(_limit(PER_MINUTE_ENV), _limit(PER_DAY_ENV))

    def check(self, client: str) -> tuple[str, int] | None:
        """Count one question. Returns None if allowed, else (message, seconds to wait) and counts nothing."""
        with self._lock:
            now = self._clock()
            if self.per_day:
                _drop_older(self._all, now - DAY)
                if len(self._all) >= self.per_day:
                    return "The daily question limit for this demo is reached.", _wait(self._all, DAY, now)
            if self.per_minute:
                self._forget_idle_clients(now)
                recent = self._by_client.setdefault(client, deque())
                if len(recent) >= self.per_minute:
                    wait = _wait(recent, MINUTE, now)
                    return f"Too many questions in a minute. Try again in {wait} seconds.", wait
                recent.append(now)
            if self.per_day:
                self._all.append(now)
            return None

    def _forget_idle_clients(self, now: float) -> None:
        for client, times in list(self._by_client.items()):
            _drop_older(times, now - MINUTE)
            if not times:
                del self._by_client[client]


def _limit(name: str) -> int:
    value = os.environ.get(name, "").strip()
    if not value:
        return 0
    if not value.isdigit():
        raise ValueError(f"{name} must be a whole number (0 = no limit), not {value!r}")
    return int(value)


def _drop_older(times: deque[float], cutoff: float) -> None:
    while times and times[0] <= cutoff:
        times.popleft()


def _wait(times: deque[float], window: float, now: float) -> int:
    return max(1, math.ceil(times[0] + window - now))
