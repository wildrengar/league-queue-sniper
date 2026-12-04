"""
Unit tests for rate limiter.
"""

import asyncio
import pytest
import time
from unittest.mock import AsyncMock, MagicMock, patch

from lolnotifier.rate_limiter import RateLimitWindow, TokenBucket, RateLimiter
from lolnotifier.constants import DEFAULT_APP_RATE_LIMIT_PER_SEC, DEFAULT_APP_RATE_LIMIT_PER_2MIN


class TestRateLimitWindow:
    """Tests for RateLimitWindow."""

    def test_add_request(self):
        window = RateLimitWindow(limit=5, window_seconds=1.0)
        now = time.monotonic()

        window.add_request(now)
        window.add_request(now)

        assert window.get_current_usage(now) == 2
        assert window.get_available(now) == 3

    def test_cleanup_old_requests(self):
        window = RateLimitWindow(limit=5, window_seconds=1.0)
        now = time.monotonic()

        window.add_request(now - 2.0)  # Outside window
        window.add_request(now - 0.5)  # Inside window
        window.add_request(now)

        assert window.get_current_usage(now) == 2
        assert window.get_available(now) == 3

    def test_time_until_available(self):
        window = RateLimitWindow(limit=2, window_seconds=1.0)
        now = time.monotonic()

        window.add_request(now)
        window.add_request(now)

        # Should wait until oldest request expires
        wait = window.time_until_available(now)
        assert wait > 0.9  # Almost 1 second
        assert wait <= 1.0

    def test_update_limit(self):
        window = RateLimitWindow(limit=10, window_seconds=1.0)
        window.update_limit(20)
        assert window.limit == 20

        # Limit should not go below 1
        window.update_limit(0)
        assert window.limit == 1


class TestTokenBucket:
    """Tests for TokenBucket."""

    def test_initial_tokens(self):
        bucket = TokenBucket(rate_per_sec=10, capacity=20)
        assert bucket.tokens == 20

    def test_consume_available(self):
        bucket = TokenBucket(rate_per_sec=10, capacity=10)
        wait = bucket.consume(5)
        assert wait == 0.0
        assert bucket.tokens == 5

    def test_consume_not_enough(self):
        bucket = TokenBucket(rate_per_sec=10, capacity=10)
        bucket.consume(10)  # Empty the bucket
        wait = bucket.consume(5)
        # wait should be approximately 0.5 (5 tokens / 10 per sec)
        assert 0.4 < wait < 0.6

    def test_refill_over_time(self):
        bucket = TokenBucket(rate_per_sec=10, capacity=10)
        bucket.consume(10)  # Empty

        # Simulate time passing
        with patch('time.monotonic') as mock_time:
            mock_time.return_value = bucket.last_update + 0.5
            wait = bucket.consume(5)
            assert wait == 0.0  # 5 tokens refilled in 0.5s
            assert bucket.tokens == 0

    def test_update_rate(self):
        bucket = TokenBucket(rate_per_sec=10, capacity=20)
        bucket.update_rate(20)
        assert bucket.rate == 20
        assert bucket.capacity == 40


class TestRateLimiter:
    """Tests for RateLimiter."""

    @pytest.fixture
    def limiter(self):
        return RateLimiter(
            app_limit_per_sec=10,
            app_limit_per_2min=100,
            safety_margin=0.1,
        )

    @pytest.mark.asyncio
    async def test_acquire_immediate(self, limiter):
        wait = await limiter.acquire()
        assert wait == 0.0

    @pytest.mark.asyncio
    async def test_acquire_respects_per_second(self, limiter):
        # Fill up the per-second window
        for _ in range(9):  # limit is 10 * 0.9 = 9
            await limiter.acquire()

        # Next request should wait
        wait = await limiter.acquire()
        assert wait > 0.0

    @pytest.mark.asyncio
    async def test_acquire_respects_per_2min(self, limiter):
        # Use a small limit for 2min window
        limiter.app_window_2min = RateLimitWindow(limit=5, window_seconds=120.0)

        for _ in range(5):
            await limiter.acquire()

        wait = await limiter.acquire()
        assert wait > 0.0

    @pytest.mark.asyncio
    async def test_record_response_updates_limits(self, limiter):
        headers = {
            "X-App-Rate-Limit": "200:120,50:1",
            "X-App-Rate-Limit-Count": "10:120,5:1",
        }
        limiter.record_response(headers)

        # Limits should be updated with safety margin
        assert limiter.app_window_sec.limit == 45  # 50 * 0.9
        assert limiter.app_window_2min.limit == 180  # 200 * 0.9

    @pytest.mark.asyncio
    async def test_record_response_retry_after(self, limiter):
        headers = {"Retry-After": "5"}
        limiter.record_response(headers)

        # Should pause globally
        assert limiter._global_pause_until > time.monotonic()
        assert limiter._global_pause_until - time.monotonic() <= 5.1

    @pytest.mark.asyncio
    async def test_wait_for_slot(self, limiter):
        # Should return immediately when slots available
        await limiter.wait_for_slot()

    def test_get_usage_stats(self, limiter):
        stats = limiter.get_usage_stats()

        assert "app_per_sec" in stats
        assert "app_per_2min" in stats
        assert stats["app_per_sec"]["limit"] == 9  # 10 * 0.9

    def test_get_required_interval(self, limiter):
        # 5 players, 9 req/s available = 5/9 seconds between requests per player
        interval = limiter.get_required_interval(5)
        assert interval > 0

    @pytest.mark.asyncio
    async def test_method_limits(self, limiter):
        headers = {
            "X-Method-Rate-Limit": "5:1",
            "X-Method-Rate-Limit-Count": "2:1",
        }
        limiter.record_response(headers)

        # Method limit should be created
        assert limiter.method_window_sec is not None
        assert limiter.method_window_sec.limit == 4  # 5 * 0.9