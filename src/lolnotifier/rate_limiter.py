"""
Token bucket rate limiter with dual sliding window (per-second and per-2-minute).
Respects Riot API rate limit headers and learns limits at runtime.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Optional

from lolnotifier.models import RateLimitInfo
from lolnotifier.constants import (
    DEFAULT_APP_RATE_LIMIT_PER_SEC,
    DEFAULT_APP_RATE_LIMIT_PER_2MIN,
    RATE_LIMIT_HEADER_APP_LIMIT,
    RATE_LIMIT_HEADER_APP_COUNT,
    RATE_LIMIT_HEADER_METHOD_LIMIT,
    RATE_LIMIT_HEADER_METHOD_COUNT,
    RATE_LIMIT_HEADER_RETRY_AFTER,
)

logger = logging.getLogger(__name__)


@dataclass
class RateLimitWindow:
    """Sliding window rate limit tracker."""
    limit: int
    window_seconds: float
    requests: list = field(default_factory=list)  # timestamps of requests

    def add_request(self, timestamp: float) -> None:
        """Record a request at the given timestamp."""
        self.requests.append(timestamp)
        self._cleanup(timestamp)

    def _cleanup(self, timestamp: float) -> None:
        """Remove requests outside the window."""
        cutoff = timestamp - self.window_seconds
        self.requests = [t for t in self.requests if t > cutoff]

    def get_current_usage(self, timestamp: float) -> int:
        """Get current request count in window."""
        self._cleanup(timestamp)
        return len(self.requests)

    def get_available(self, timestamp: float) -> int:
        """Get available requests in window."""
        return max(0, self.limit - self.get_current_usage(timestamp))

    def time_until_available(self, timestamp: float) -> float:
        """Seconds until a request slot is available."""
        self._cleanup(timestamp)
        if len(self.requests) < self.limit:
            return 0.0
        # Oldest request expires first
        oldest = self.requests[0]
        return max(0.0, oldest + self.window_seconds - timestamp)

    def update_limit(self, new_limit: int) -> None:
        """Update the limit (e.g., from response headers)."""
        self.limit = max(1, new_limit)


class TokenBucket:
    """Token bucket for smooth rate limiting."""

    def __init__(self, rate_per_sec: float, capacity: Optional[int] = None):
        self.rate = rate_per_sec
        self.capacity = capacity or int(rate_per_sec * 2)
        self.tokens = float(self.capacity)
        self.last_update = time.monotonic()

    def consume(self, tokens: int = 1) -> float:
        """Consume tokens, return wait time if not enough."""
        now = time.monotonic()
        elapsed = now - self.last_update
        self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
        self.last_update = now

        if self.tokens >= tokens:
            self.tokens -= tokens
            return 0.0

        # Not enough tokens, calculate wait time
        needed = tokens - self.tokens
        wait_time = needed / self.rate
        return wait_time

    def update_rate(self, new_rate: float) -> None:
        """Update the refill rate."""
        self.rate = max(0.1, new_rate)
        self.capacity = max(1, int(self.rate * 2))


class RateLimiter:
    """
    Dual-window rate limiter for Riot API.
    Tracks both per-second and per-2-minute limits from response headers.
    """

    def __init__(
        self,
        app_limit_per_sec: int = DEFAULT_APP_RATE_LIMIT_PER_SEC,
        app_limit_per_2min: int = DEFAULT_APP_RATE_LIMIT_PER_2MIN,
        safety_margin: float = 0.1,
    ):
        # Apply safety margin
        effective_per_sec = max(1, int(app_limit_per_sec * (1 - safety_margin)))
        effective_per_2min = max(1, int(app_limit_per_2min * (1 - safety_margin)))

        self.app_window_sec = RateLimitWindow(effective_per_sec, 1.0)
        self.app_window_2min = RateLimitWindow(effective_per_2min, 120.0)

        # Method limits (optional, per-endpoint)
        self.method_window_sec: Optional[RateLimitWindow] = None
        self.method_window_2min: Optional[RateLimitWindow] = None

        self.safety_margin = safety_margin
        self._lock = asyncio.Lock()
        self._retry_after: Optional[float] = None
        self._global_pause_until: float = 0.0

    async def acquire(self, tokens: int = 1) -> float:
        """
        Acquire permission to make requests.
        Returns the wait time in seconds (0 if immediate).
        """
        async with self._lock:
            now = time.monotonic()

            # Check global pause (from 429 Retry-After)
            if now < self._global_pause_until:
                wait = self._global_pause_until - now
                logger.warning(f"Rate limiter paused globally, waiting {wait:.1f}s")
                return wait

            # Check both windows
            wait_sec = self.app_window_sec.time_until_available(now)
            wait_2min = self.app_window_2min.time_until_available(now)

            # Also check method limits if set
            if self.method_window_sec:
                wait_sec = max(wait_sec, self.method_window_sec.time_until_available(now))
            if self.method_window_2min:
                wait_2min = max(wait_2min, self.method_window_2min.time_until_available(now))

            max_wait = max(wait_sec, wait_2min)

            if max_wait > 0:
                logger.debug(f"Rate limit wait: {max_wait:.3f}s (sec: {wait_sec:.3f}, 2min: {wait_2min:.3f})")
                return max_wait

            # Consume tokens
            self.app_window_sec.add_request(now)
            self.app_window_2min.add_request(now)
            if self.method_window_sec:
                self.method_window_sec.add_request(now)
            if self.method_window_2min:
                self.method_window_2min.add_request(now)

            return 0.0

    def record_response(self, headers: dict[str, str]) -> None:
        """Update limits from response headers."""
        info = RateLimitInfo.from_headers(headers)

        # Update app limits if learned from headers
        if info.app_limit_per_sec > 0:
            self.app_window_sec.update_limit(
                max(1, int(info.app_limit_per_sec * (1 - self.safety_margin)))
            )
        if info.app_limit_per_2min > 0:
            self.app_window_2min.update_limit(
                max(1, int(info.app_limit_per_2min * (1 - self.safety_margin)))
            )

        # Update method limits if present
        if info.method_limit_per_sec and info.method_limit_per_sec > 0:
            if self.method_window_sec is None:
                self.method_window_sec = RateLimitWindow(
                    max(1, int(info.method_limit_per_sec * (1 - self.safety_margin))),
                    1.0
                )
            else:
                self.method_window_sec.update_limit(
                    max(1, int(info.method_limit_per_sec * (1 - self.safety_margin)))
                )

        if info.method_limit_per_2min and info.method_limit_per_2min > 0:
            if self.method_window_2min is None:
                self.method_window_2min = RateLimitWindow(
                    max(1, int(info.method_limit_per_2min * (1 - self.safety_margin))),
                    120.0
                )
            else:
                self.method_window_2min.update_limit(
                    max(1, int(info.method_limit_per_2min * (1 - self.safety_margin)))
                )

        # Handle Retry-After (429 response)
        if info.retry_after and info.retry_after > 0:
            self._global_pause_until = time.monotonic() + info.retry_after
            logger.warning(f"Rate limit hit (429), pausing all requests for {info.retry_after}s")

    def get_usage_stats(self) -> dict:
        """Get current usage statistics."""
        now = time.monotonic()
        return {
            "app_per_sec": {
                "limit": self.app_window_sec.limit,
                "used": self.app_window_sec.get_current_usage(now),
                "available": self.app_window_sec.get_available(now),
            },
            "app_per_2min": {
                "limit": self.app_window_2min.limit,
                "used": self.app_window_2min.get_current_usage(now),
                "available": self.app_window_2min.get_available(now),
            },
            "method_per_sec": (
                {
                    "limit": self.method_window_sec.limit,
                    "used": self.method_window_sec.get_current_usage(now),
                    "available": self.method_window_sec.get_available(now),
                }
                if self.method_window_sec else None
            ),
            "method_per_2min": (
                {
                    "limit": self.method_window_2min.limit,
                    "used": self.method_window_2min.get_current_usage(now),
                    "available": self.method_window_2min.get_available(now),
                }
                if self.method_window_2min else None
            ),
            "paused_until": self._global_pause_until if self._global_pause_until > time.monotonic() else None,
        }

    def get_required_interval(self, player_count: int) -> float:
        """
        Calculate minimum interval (seconds) between requests for N players
        to stay within rate limits.
        """
        now = time.monotonic()

        # Based on per-second limit (more restrictive for frequent polling)
        available_per_sec = self.app_window_sec.get_available(now)
        if available_per_sec <= 0:
            return 1.0  # Fallback

        # We need to make player_count requests per interval
        # So interval = player_count / rate_per_sec
        effective_rate = self.app_window_sec.limit
        return player_count / effective_rate

    async def wait_for_slot(self, tokens: int = 1) -> None:
        """Wait until a rate limit slot is available."""
        while True:
            wait = await self.acquire(tokens)
            if wait <= 0:
                return
            await asyncio.sleep(min(wait, 0.5))  # Sleep in small chunks to check for pause