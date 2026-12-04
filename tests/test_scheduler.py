"""
Unit tests for adaptive scheduler.
"""

import asyncio
import pytest
import time
from unittest.mock import AsyncMock, MagicMock, patch

from lolnotifier.scheduler import AdaptiveScheduler, ScheduledPlayer
from lolnotifier.rate_limiter import RateLimiter
from lolnotifier.models import PlayerStateInfo, SchedulerStats, PlayerState
from lolnotifier.constants import PlayerState, Platform, RegionalCluster
from lolnotifier.models import RiotId
from datetime import datetime


def create_player_state(player_id="TestPlayer#TAG", state=PlayerState.IDLE, game_duration=0):
    """Create a valid PlayerStateInfo for testing."""
    riot_id = RiotId.parse(player_id)
    p = PlayerStateInfo(
        player_id=player_id,
        riot_id=riot_id,
        platform=Platform.LA2,
        region=RegionalCluster.AMERICAS,
        state=state,
    )
    if game_duration > 0:
        # Set game_start_time to simulate a game that started game_duration seconds ago
        p.game_start_time = int((datetime.utcnow().timestamp() - game_duration) * 1000)
    return p


class TestScheduler:
    """Tests for AdaptiveScheduler."""

    @pytest.fixture
    def rate_limiter(self):
        return RateLimiter(
            app_limit_per_sec=20,
            app_limit_per_2min=100,
            safety_margin=0.1,
        )

    @pytest.fixture
    def state_manager(self):
        mock = MagicMock()
        mock.get_player_state = MagicMock()
        return mock

    @pytest.fixture
    def check_callback(self):
        return AsyncMock(return_value=[])

    @pytest.fixture
    def scheduler(self, state_manager, rate_limiter, check_callback):
        # Disable dynamic budget for consistent test behavior
        import lolnotifier.config as config_module
        original_load = config_module.load_config

        def mock_load_config(path=None):
            cfg = original_load(path)
            cfg.scheduler.dynamic_budget = False
            return cfg

        config_module.load_config = mock_load_config
        try:
            yield AdaptiveScheduler(
                state_manager=state_manager,
                rate_limiter=rate_limiter,
                check_callback=check_callback,
            )
        finally:
            config_module.load_config = original_load

    def test_add_player_idle(self, scheduler):
        state = create_player_state("Test#TAG", PlayerState.IDLE)
        scheduler.add_player("Test#TAG", state)

        player = scheduler._players["Test#TAG"]
        assert player.interval == 45.0  # idle_interval
        assert player.priority == 3
        assert player.tier == 3

    def test_add_player_in_game_late(self, scheduler):
        state = create_player_state("Test#TAG", PlayerState.IN_GAME, game_duration=1600)  # > late_game_threshold (1500)

        scheduler.add_player("Test#TAG", state)

        player = scheduler._players["Test#TAG"]
        assert player.interval == 4.0  # late_game_interval
        assert player.priority == 0
        assert player.tier == 0

    def test_add_player_in_game_early(self, scheduler):
        state = create_player_state("Test#TAG", PlayerState.IN_GAME, game_duration=300)

        scheduler.add_player("Test#TAG", state)

        player = scheduler._players["Test#TAG"]
        assert player.interval == 20.0  # early_game_interval
        assert player.priority == 2
        assert player.tier == 2

    def test_update_player_state_change(self, scheduler):
        state_idle = create_player_state("Test#TAG", PlayerState.IDLE)
        scheduler.add_player("Test#TAG", state_idle)

        # Change to in_game (late game - 1600s > 1500s threshold)
        state_in_game = create_player_state("Test#TAG", PlayerState.IN_GAME, game_duration=1600)

        scheduler.update_player("Test#TAG", state_in_game)

        player = scheduler._players["Test#TAG"]
        assert player.state == PlayerState.IN_GAME
        assert player.interval == 4.0  # late_game_interval
        assert player.priority == 0
        assert player.tier == 0

    def test_calculate_required_rps(self, scheduler):
        # Add players with different intervals
        for i in range(5):
            state = create_player_state(f"Player{i}#TAG", PlayerState.IDLE)
            scheduler.add_player(f"Player{i}#TAG", state)

        # 5 players * (1/45) = 0.111 req/s
        rps = scheduler._calculate_required_rps()
        assert abs(rps - 5/45) < 0.01

    def test_scale_intervals_degraded(self, scheduler, rate_limiter):
        # Reduce available rate limit to force scaling
        rate_limiter.app_window_sec.limit = 1  # Very low limit, effective = 0.9 with 0.1 margin

        # Add many players - need required_rps > available_rps (0.9)
        # 50 players at 45s interval = 50/45 = 1.11 req/s > 0.9
        for i in range(50):
            state = create_player_state(f"Player{i}#TAG", PlayerState.IDLE)
            scheduler.add_player(f"Player{i}#TAG", state)

        # Should trigger degraded mode
        result = scheduler._scale_intervals()
        assert result is True
        assert scheduler._degraded_mode is True

        # Intervals should be scaled up
        for player in scheduler._players.values():
            assert player.interval > 45.0

    def test_scale_intervals_not_degraded(self, scheduler, rate_limiter):
        # High limit, few players
        rate_limiter.app_window_sec.limit = 100

        for i in range(3):
            state = create_player_state(f"Player{i}#TAG", PlayerState.IDLE)
            scheduler.add_player(f"Player{i}#TAG", state)

        result = scheduler._scale_intervals()
        assert result is False
        assert scheduler._degraded_mode is False

    def test_get_stats(self, scheduler):
        # Add players
        for i in range(3):
            if i < 2:
                state = create_player_state(f"Player{i}#TAG", PlayerState.IN_GAME, game_duration=800)
            else:
                state = create_player_state(f"Player{i}#TAG", PlayerState.IDLE)
            scheduler.add_player(f"Player{i}#TAG", state)

        stats = scheduler.get_stats()

        assert stats.total_players == 3
        assert stats.in_game_players == 2
        assert stats.idle_players == 1
        assert stats.unknown_players == 0
        assert stats.requests_per_second > 0

    @pytest.mark.asyncio
    async def test_tick_processes_due_players(self, scheduler, check_callback):
        # Add a player due now
        state = create_player_state("Test#TAG", PlayerState.IDLE)
        scheduler.add_player("Test#TAG", state)

        # Force next_check to now
        scheduler._players["Test#TAG"].next_check = time.monotonic() - 1

        # Scheduler must be running for _tick to process players
        scheduler._running = True

        await scheduler._tick()

        # Check should have been called
        check_callback.assert_called_once_with("Test#TAG")

    @pytest.mark.asyncio
    async def test_tick_respects_rate_limit(self, scheduler, rate_limiter, check_callback):
        # Fill rate limit
        rate_limiter.app_window_sec.limit = 1
        await rate_limiter.acquire()  # Use the only slot

        state = create_player_state("Test#TAG", PlayerState.IDLE)
        scheduler.add_player("Test#TAG", state)
        scheduler._players["Test#TAG"].next_check = time.monotonic() - 1

        # Scheduler must be running
        scheduler._running = True

        await scheduler._tick()

        # Should not call check because rate limited
        check_callback.assert_not_called()

        # Player should be rescheduled
        assert scheduler._players["Test#TAG"].next_check > time.monotonic()