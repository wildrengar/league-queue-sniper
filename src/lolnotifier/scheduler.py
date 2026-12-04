"""
Adaptive scheduler for distributing API requests across players.
Prioritizes IN_GAME players, respects rate limits, handles jitter.
Dynamic budget allocation: fewer in-game players = faster checks.
Late-game boost: after threshold, check more frequently.
"""

import asyncio
import logging
import random
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Awaitable, List

from lolnotifier.models import PlayerStateInfo, SchedulerStats, PlayerState
from lolnotifier.state_machine import StateMachineManager, StateTransition
from lolnotifier.rate_limiter import RateLimiter
from lolnotifier.config import get_config

logger = logging.getLogger(__name__)


@dataclass
class ScheduledPlayer:
    """Player with scheduling metadata."""
    player_id: str
    state: PlayerState
    next_check: float = 0.0  # Monotonic timestamp
    interval: float = 45.0
    game_duration: int = 0
    priority: int = 0  # Lower = higher priority
    # Priority tier: 0=late_game, 1=mid_game, 2=early_game, 3=idle
    tier: int = 3


class AdaptiveScheduler:
    """
    Distributes API requests across players with adaptive intervals.
    - Prioritizes IN_GAME players (shorter intervals)
    - Uses early_game_interval for new games (< early_game_threshold)
    - Uses in_game_interval for mid-game
    - Uses late_game_interval for late games (>= late_game_threshold)
    - Dynamic budget: fewer in-game players = proportionally faster checks
    - Scales intervals if rate limit budget exceeded (degraded mode)
    - Adds jitter to prevent thundering herd
    """

    def __init__(
        self,
        state_manager: StateMachineManager,
        rate_limiter: RateLimiter,
        check_callback: Callable[[str], Awaitable[List[StateTransition]]],
    ):
        self.state_manager = state_manager
        self.rate_limiter = rate_limiter
        self.check_callback = check_callback

        config = get_config()
        self.idle_interval = config.scheduler.idle_interval
        self.in_game_interval = config.scheduler.in_game_interval
        self.early_game_interval = config.scheduler.early_game_interval
        self.early_game_threshold = config.scheduler.early_game_threshold
        self.late_game_threshold = config.scheduler.late_game_threshold
        self.late_game_interval = config.scheduler.late_game_interval
        self.dynamic_budget = config.scheduler.dynamic_budget
        self.min_players_for_dynamic = config.scheduler.min_players_for_dynamic
        self.safety_margin = config.scheduler.safety_margin
        self.max_players = config.general.max_players

        self._players: dict[str, ScheduledPlayer] = {}
        self._running = False
        self._task: asyncio.Task | None = None
        self._jitter_factor = 0.1  # ±10% jitter

        # Stats
        self._last_warning_log = 0.0
        self._degraded_mode = False

    def add_player(self, player_id: str, state: PlayerStateInfo) -> None:
        """Add or update a player in the scheduler."""
        interval = self._calculate_interval(state)
        now = time.monotonic()

        # Initial jitter
        jitter = random.uniform(-self._jitter_factor, self._jitter_factor) * interval
        next_check = now + interval + jitter

        priority, tier = self._get_priority_and_tier(state)

        self._players[player_id] = ScheduledPlayer(
            player_id=player_id,
            state=state.state,
            next_check=next_check,
            interval=interval,
            game_duration=state.get_game_duration_seconds() or 0,
            priority=priority,
            tier=tier,
        )

    def remove_player(self, player_id: str) -> None:
        """Remove a player from the scheduler."""
        self._players.pop(player_id, None)

    def update_player(self, player_id: str, state: PlayerStateInfo) -> None:
        """Update player state and recalculate interval."""
        if player_id not in self._players:
            self.add_player(player_id, state)
            return

        player = self._players[player_id]
        old_state = player.state
        old_interval = player.interval
        old_tier = player.tier

        player.state = state.state
        player.game_duration = state.get_game_duration_seconds() or 0
        player.interval = self._calculate_interval(state)
        player.priority, player.tier = self._get_priority_and_tier(state)

        # If interval or tier changed significantly, reschedule next check
        if abs(player.interval - old_interval) > 1.0 or player.tier != old_tier:
            now = time.monotonic()
            jitter = random.uniform(-self._jitter_factor, self._jitter_factor) * player.interval
            player.next_check = now + player.interval + jitter

        # Log state/tier changes
        if old_state != state.state or old_tier != player.tier:
            tier_name = ["late_game", "mid_game", "early_game", "idle"][player.tier]
            logger.info(
                f"[{player_id}] Scheduler: {old_state.value} -> {state.state.value}, "
                f"tier={tier_name}, interval={player.interval:.1f}s"
            )

    def _calculate_interval(self, state: PlayerStateInfo) -> float:
        """
        Calculate check interval based on player state, game duration, and dynamic budget.
        Returns interval in seconds.
        """
        if state.is_in_game():
            duration = state.get_game_duration_seconds() or 0

            # Determine base interval by game phase
            if duration >= self.late_game_threshold:
                base = float(self.late_game_interval)        # Late game: fastest
            elif duration < self.early_game_threshold:
                base = float(self.early_game_interval)       # Early game: slowest
            else:
                base = float(self.in_game_interval)          # Mid game: medium

            # Dynamic budget allocation: fewer in-game players = faster checks
            if self.dynamic_budget:
                in_game_count = sum(
                    1 for p in self._players.values()
                    if p.state == PlayerState.IN_GAME
                )
                if in_game_count > 0 and in_game_count < self.min_players_for_dynamic:
                    # Scale down interval proportionally (e.g., 3 players -> 3/5 = 0.6x)
                    # But never below late_game_interval floor
                    boost = in_game_count / self.min_players_for_dynamic
                    base = max(float(self.late_game_interval), base * boost)

            return base

        return float(self.idle_interval)

    def _get_priority_and_tier(self, state: PlayerStateInfo) -> tuple[int, int]:
        """
        Get priority and tier for a player.
        Returns (priority, tier) where lower = higher priority.
        Tier: 0=late_game, 1=mid_game, 2=early_game, 3=idle
        """
        if state.is_in_game():
            duration = state.get_game_duration_seconds() or 0
            if duration >= self.late_game_threshold:
                return 0, 0  # Late game - highest priority
            elif duration < self.early_game_threshold:
                return 2, 2  # Early game - lower priority
            else:
                return 1, 1  # Mid game - medium priority
        return 3, 3  # Idle - lowest priority

    def _calculate_required_rps(self) -> float:
        """Calculate required requests per second for current player set."""
        total_rps = 0.0
        for player in self._players.values():
            total_rps += 1.0 / player.interval
        return total_rps

    def _get_available_rps(self) -> float:
        """Get available requests per second from rate limiter (with safety margin)."""
        stats = self.rate_limiter.get_usage_stats()
        app_per_sec = stats["app_per_sec"]
        return app_per_sec["limit"] * (1 - self.safety_margin)

    def _get_tier_players(self, tier: int) -> List[ScheduledPlayer]:
        """Get all players in a specific tier."""
        return [p for p in self._players.values() if p.tier == tier]

    def _calculate_tier_rps(self, tier: int) -> float:
        """Calculate RPS required for a specific tier."""
        return sum(1.0 / p.interval for p in self._get_tier_players(tier))

    def _scale_intervals(self) -> bool:
        """
        Scale intervals if total demand exceeds budget.
        Allocates budget by tier: late_game > mid_game > early_game > idle
        Returns True if scaling was applied (degraded mode).
        """
        required_rps = self._calculate_required_rps()
        available_rps = self._get_available_rps()

        if required_rps <= available_rps:
            if self._degraded_mode:
                self._degraded_mode = False
                logger.info("Scheduler: Exited degraded mode, intervals restored")
            return False

        # Need to scale up intervals - allocate budget by tier priority
        self._degraded_mode = True

        # Budget allocation ratios by tier (must sum to 1.0)
        # Late game gets most budget, idle gets least
        tier_budget_ratio = {
            0: 0.50,  # late_game: 50% of budget
            1: 0.25,  # mid_game: 25%
            2: 0.15,  # early_game: 15%
            3: 0.10,  # idle: 10%
        }

        # Calculate current RPS per tier
        tier_rps = {tier: self._calculate_tier_rps(tier) for tier in range(4)}
        total_tier_rps = sum(tier_rps.values())

        # Allocate available RPS by priority
        for tier in range(4):
            target_rps = available_rps * tier_budget_ratio[tier]
            current_rps = tier_rps[tier]

            if current_rps > 0 and current_rps > target_rps:
                # Scale this tier's intervals
                scale_factor = current_rps / target_rps
                players = self._get_tier_players(tier)
                for player in players:
                    player.interval *= scale_factor
                    # Reschedule if overdue
                    now = time.monotonic()
                    if player.next_check < now:
                        jitter = random.uniform(-self._jitter_factor, self._jitter_factor) * player.interval
                        player.next_check = now + player.interval + jitter

        # Log warning (throttled)
        now = time.time()
        if now - self._last_warning_log > 60:
            logger.warning(
                f"Scheduler: Degraded mode active. Required {required_rps:.2f} req/s, "
                f"available {available_rps:.2f} req/s. Budget reallocated by tier."
            )
            self._last_warning_log = now

        return True

    def get_stats(self) -> SchedulerStats:
        """Get current scheduler statistics."""
        idle = sum(1 for p in self._players.values() if p.state == PlayerState.IDLE)
        in_game = sum(1 for p in self._players.values() if p.state == PlayerState.IN_GAME)
        unknown = sum(1 for p in self._players.values() if p.state == PlayerState.UNKNOWN)

        # Late game subset
        late_game = sum(
            1 for p in self._players.values()
            if p.state == PlayerState.IN_GAME and p.tier == 0
        )

        required_rps = self._calculate_required_rps()
        available_rps = self._get_available_rps()

        stats = self.rate_limiter.get_usage_stats()
        app_used = stats["app_per_sec"]["used"]
        app_limit = stats["app_per_sec"]["limit"]
        usage_pct = (app_used / app_limit * 100) if app_limit > 0 else 0

        # Effective intervals (averages by tier)
        tier_intervals = {tier: [] for tier in range(4)}
        for p in self._players.values():
            tier_intervals[p.tier].append(p.interval)

        def avg(lst):
            return int(sum(lst) / len(lst)) if lst else 0

        return SchedulerStats(
            total_players=len(self._players),
            idle_players=idle,
            in_game_players=in_game,
            unknown_players=unknown,
            requests_per_second=required_rps,
            rate_limit_usage_pct=usage_pct,
            interval_degraded=self._degraded_mode,
            effective_idle_interval=avg(tier_intervals[3]) or self.idle_interval,
            effective_in_game_interval=avg(tier_intervals[1]) or self.in_game_interval,
            last_updated=datetime.utcnow(),
        )

    async def run(self) -> None:
        """Main scheduler loop."""
        self._running = True
        logger.info("Scheduler started")

        while self._running:
            try:
                await self._tick()
                await asyncio.sleep(0.5)  # Check every 500ms
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.exception(f"Scheduler error: {e}")
                await asyncio.sleep(1.0)

        logger.info("Scheduler stopped")

    async def _tick(self) -> None:
        """Single scheduler tick - check due players."""
        now = time.monotonic()

        # Check for degraded mode / budget reallocation
        self._scale_intervals()

        # Find players due for check
        due_players = [
            p for p in self._players.values()
            if p.next_check <= now
        ]

        if not due_players:
            return

        # Sort by priority (high priority first), then by next_check
        due_players.sort(key=lambda p: (p.priority, p.next_check))

        # Process due players
        for player in due_players:
            if not self._running:
                break

            # Double-check rate limit before each request
            wait = await self.rate_limiter.acquire()
            if wait > 0:
                # Rate limited, reschedule this player
                player.next_check = now + wait
                continue

            # Update next check time with jitter
            jitter = random.uniform(-self._jitter_factor, self._jitter_factor) * player.interval
            player.next_check = now + player.interval + jitter

            # Perform check
            try:
                transitions = await self.check_callback(player.player_id)
                for transition in transitions:
                    # Update scheduler with new state
                    state = self.state_manager.get_player_state(transition.player_id)
                    if state:
                        self.update_player(transition.player_id, state)
            except Exception as e:
                logger.error(f"[{player.player_id}] Check failed: {e}")

    def start(self) -> None:
        """Start the scheduler as a background task."""
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        """Stop the scheduler."""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None