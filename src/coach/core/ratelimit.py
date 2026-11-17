"""In-memory sliding-window limits for sign-in and other abusable actions.

One app process holds the counts, which fits the single app container we deploy. With more
than one app process, move this to Redis so the limits are shared.
"""

import time
from collections import defaultdict, deque
from collections.abc import Callable


class RateLimiter:
    def __init__(
        self, limit: int, window_seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.limit = limit
        self.window = window_seconds
        self._clock = clock
        self._hits: defaultdict[str, deque[float]] = defaultdict(deque)

    def _recent(self, key: str) -> deque[float]:
        hits = self._hits[key]
        cutoff = self._clock() - self.window
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if not hits:
            del self._hits[key]  # keeps memory bounded by active keys
            return deque()
        return hits

    def blocked(self, key: str) -> bool:
        return len(self._recent(key)) >= self.limit

    def hit(self, key: str) -> None:
        self._recent(key)
        self._hits[key].append(self._clock())

    def reset(self, key: str) -> None:
        self._hits.pop(key, None)


class Limits:
    """The app's limits, created per app so tests never share counts."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        quarter_hour = 15 * 60
        # wrong passwords for one account, from anywhere
        self.login_email = RateLimiter(5, quarter_hour, clock)
        # wrong passwords from one address, across accounts
        self.login_ip = RateLimiter(30, quarter_hour, clock)
        # sign-up and Google sign-in attempts from one address
        self.signup_ip = RateLimiter(10, 60 * 60, clock)
        # "sync now" presses per athlete
        self.sync_user = RateLimiter(1, 60, clock)
