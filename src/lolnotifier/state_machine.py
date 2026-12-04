"""
Player state machine for game detection.
Handles transitions: UNKNOWN → IDLE | IN_GAME
Only triggers notification on IN_GAME → IDLE transition.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional, Callable, Awaitable

from lolnotifier.models import PlayerStateInfo, PlayerConfig, SpectatorGameInfo, GameEndEvent, PlayerState
from lolnotifier.riot_api import RiotApiClient, ApiError
from lolnotifier.storage import Storage
from lolnotifier.config import get_config

logger = logging.getLogger(__name__)


@dataclass
class StateTransition:
    """Represents a state transition result."""
    player_id: str
    old_state: PlayerState
    new_state: PlayerState
    game_end_event: Optional[GameEndEvent] = None
    error: Optional[str] = None


class PlayerStateMachine:
    """
    Manages state detection for a single player.
    Handles false positive prevention with 404 confirmation.
    """

    def __init__(
        self,
        player_config: PlayerConfig,
        api_client: RiotApiClient,
        storage: Storage,
        confirm_404: bool = True,
        confirm_404_delay: float = 0.1,
        match_v5_enrichment: bool = False,
        on_game_end: Optional[Callable[[GameEndEvent], Awaitable[None]]] = None,
    ):
        self.player_config = player_config
        self.api_client = api_client
        self.storage = storage
        self.confirm_404 = confirm_404
        self.confirm_404_delay = confirm_404_delay
        self.match_v5_enrichment = match_v5_enrichment
        self.on_game_end = on_game_end

        self.player_id = str(player_config.riot_id)
        self._state: Optional[PlayerStateInfo] = None
        self._pending_404_confirmation: bool = False
        _last_game_id: Optional[int] = None

    @property
    def state(self) -> Optional[PlayerStateInfo]:
        return self._state

    @property
    def current_state(self) -> PlayerState:
        return self._state.state if self._state else PlayerState.UNKNOWN

    async def initialize(self) -> None:
        """Load state from storage or create new."""
        self._state = await self.storage.load_player_state(self.player_id)
        if self._state is None:
            self._state = PlayerStateInfo(
                player_id=self.player_id,
                riot_id=self.player_config.riot_id,
                platform=self.player_config.platform,
                region=self.player_config.get_region(),
            )
            logger.info(f"[{self.player_id}] Initialized new player state")
        else:
            logger.info(f"[{self.player_id}] Loaded state: {self._state.state.value}")

    async def check_state(self) -> StateTransition:
        """
        Check current game state via Spectator API.
        Returns transition info if state changed.
        """
        if self._state is None:
            await self.initialize()

        old_state = self._state.state
        transition = StateTransition(
            player_id=self.player_id,
            old_state=old_state,
            new_state=old_state,
        )

        try:
            # Query Spectator API
            game_info = await self.api_client.get_active_game(
                self._state.puuid or "",
                self._state.platform
            )

            if game_info is None:
                # 404 - Player not in game
                transition = await self._handle_404()
            else:
                # 200 - Player in game
                transition = await self._handle_200(game_info)

        except ApiError as e:
            # API errors (5xx, 429, network, auth) - DON'T change state
            transition.error = str(e)
            self._state.error_count += 1
            self._state.last_error = str(e)
            logger.warning(f"[{self.player_id}] API error: {e}")
            # Keep old state
            transition.new_state = old_state

        except Exception as e:
            # Unexpected errors
            transition.error = f"Unexpected error: {e}"
            self._state.error_count += 1
            self._state.last_error = str(e)
            logger.exception(f"[{self.player_id}] Unexpected error during state check")
            transition.new_state = old_state

        # Save state if changed
        if transition.new_state != old_state:
            self._state.state = transition.new_state
            self._state.last_state_change = datetime.utcnow()
            await self.storage.save_player_state(self._state)

        self._state.last_checked = datetime.utcnow()
        await self.storage.save_player_state(self._state)

        return transition

    async def _handle_200(self, game_info: SpectatorGameInfo) -> StateTransition:
        """Handle 200 response (player in game)."""
        old_state = self._state.state
        new_game_id = game_info.game_id

        # Check for game ID change (new game without visible IDLE)
        if old_state == PlayerState.IN_GAME and self._state.game_id is not None:
            if new_game_id != self._state.game_id:
                # Game changed! Treat as end of old + start of new
                logger.info(f"[{self.player_id}] Game ID changed: {self._state.game_id} -> {new_game_id}")
                return await self._handle_game_change(game_info)

        # Update game info
        self._state.puuid = self._state.puuid  # Keep existing
        self._state.game_id = game_info.game_id
        self._state.game_start_time = game_info.game_start_time
        self._state.game_length = game_info.game_length
        self._state.error_count = 0
        self._state.last_error = None

        new_state = PlayerState.IN_GAME
        transition = StateTransition(
            player_id=self.player_id,
            old_state=old_state,
            new_state=new_state,
        )

        if old_state != PlayerState.IN_GAME:
            logger.info(f"[{self.player_id}] State transition: {old_state.value} -> IN_GAME (gameId={new_game_id})")

        return transition

    async def _handle_404(self) -> StateTransition:
        """Handle 404 response (player not in game)."""
        old_state = self._state.state

        if old_state != PlayerState.IN_GAME:
            # Already IDLE or UNKNOWN, just confirm
            if old_state != PlayerState.IDLE:
                new_state = PlayerState.IDLE
                logger.info(f"[{self.player_id}] State transition: {old_state.value} -> IDLE")
                return StateTransition(
                    player_id=self.player_id,
                    old_state=old_state,
                    new_state=new_state,
                )
            return StateTransition(
                player_id=self.player_id,
                old_state=old_state,
                new_state=old_state,
            )

        # Was IN_GAME, now 404 - potential game end
        if self.confirm_404 and not self._pending_404_confirmation:
            # First 404 - schedule confirmation check
            self._pending_404_confirmation = True
            logger.info(f"[{self.player_id}] First 404 after IN_GAME, scheduling confirmation in {self.confirm_404_delay}s")
            return StateTransition(
                player_id=self.player_id,
                old_state=old_state,
                new_state=old_state,  # Keep IN_GAME for now
            )

        if self.confirm_404 and self._pending_404_confirmation:
            # Second check - confirm game end
            self._pending_404_confirmation = False
            return await self._confirm_game_end()

        # confirm_404 disabled - immediate transition
        return await self._confirm_game_end()

    async def _confirm_game_end(self) -> StateTransition:
        """Confirm game end and create event."""
        old_state = self._state.state

        # Create game end event
        detected_at = datetime.utcnow()
        event = GameEndEvent(
            player_id=self.player_id,
            riot_id=self._state.riot_id,
            platform=self._state.platform,
            detected_at=detected_at,
            game_id=self._state.game_id or 0,
            game_start_time=self._state.game_start_time or 0,
            game_length=self._state.game_length or 0,
        )

        # Optional: enrich with Match-v5 gameEndTimestamp
        if self.match_v5_enrichment and self._state.game_id and self._state.puuid:
            try:
                match_info = await self.api_client.get_match_by_id(
                    str(self._state.game_id),
                    self._state.region
                )
                if match_info.game_end_timestamp:
                    event.game_end_timestamp = match_info.game_end_timestamp
                    event.calculate_delay()
                    logger.info(f"[{self.player_id}] Game end delay: {event.detection_delay_seconds:.2f}s")
            except Exception as e:
                logger.warning(f"[{self.player_id}] Failed to enrich with Match-v5: {e}")

        # Save event
        await self.storage.save_game_end_event(event)

        # Trigger callback
        if self.on_game_end:
            try:
                await self.on_game_end(event)
            except Exception as e:
                logger.error(f"[{self.player_id}] Error in on_game_end callback: {e}")

        # Reset game info
        self._state.game_id = None
        self._state.game_start_time = None
        self._state.game_length = None

        new_state = PlayerState.IDLE
        logger.info(f"[{self.player_id}] CONFIRMED game end: {old_state.value} -> IDLE (gameId={event.game_id})")

        return StateTransition(
            player_id=self.player_id,
            old_state=old_state,
            new_state=new_state,
            game_end_event=event,
        )

    async def _handle_game_change(self, new_game_info: SpectatorGameInfo) -> StateTransition:
        """Handle game ID change (new game started without visible IDLE)."""
        old_game_id = self._state.game_id
        old_state = self._state.state

        # Create game end event for the OLD game
        detected_at = datetime.utcnow()
        event = GameEndEvent(
            player_id=self.player_id,
            riot_id=self._state.riot_id,
            platform=self._state.platform,
            detected_at=detected_at,
            game_id=old_game_id or 0,
            game_start_time=self._state.game_start_time or 0,
            game_length=self._state.game_length or 0,
        )

        # Optional enrichment
        if self.match_v5_enrichment and old_game_id and self._state.puuid:
            try:
                match_info = await self.api_client.get_match_by_id(
                    str(old_game_id),
                    self._state.region
                )
                if match_info.game_end_timestamp:
                    event.game_end_timestamp = match_info.game_end_timestamp
                    event.calculate_delay()
            except Exception:
                pass

        await self.storage.save_game_end_event(event)

        if self.on_game_end:
            try:
                await self.on_game_end(event)
            except Exception:
                pass

        # Update to new game
        self._state.game_id = new_game_info.game_id
        self._state.game_start_time = new_game_info.game_start_time
        self._state.game_length = new_game_info.game_length

        logger.info(f"[{self.player_id}] Game change detected: {old_game_id} -> {new_game_info.game_id}")

        return StateTransition(
            player_id=self.player_id,
            old_state=old_state,
            new_state=PlayerState.IN_GAME,  # Still in game
            game_end_event=event,
        )


class StateMachineManager:
    """Manages state machines for multiple players."""

    def __init__(
        self,
        api_client: RiotApiClient,
        storage: Storage,
        config: Optional[object] = None,
    ):
        self.api_client = api_client
        self.storage = storage
        self.config = config or get_config()
        self.machines: dict[str, PlayerStateMachine] = {}
        self._on_game_end_callback: Optional[Callable[[GameEndEvent], Awaitable[None]]] = None

    def set_game_end_callback(self, callback: Callable[[GameEndEvent], Awaitable[None]]) -> None:
        self._on_game_end_callback = callback

    async def add_player(self, player_config: PlayerConfig) -> PlayerStateMachine:
        """Add a player to monitor."""
        player_id = str(player_config.riot_id)

        if player_id in self.machines:
            logger.warning(f"[{player_id}] Player already monitored")
            return self.machines[player_id]

        # Resolve PUUID if not cached
        puuid = await self.storage.get_puuid(
            player_config.riot_id.game_name,
            player_config.riot_id.tag_line,
            player_config.platform
        )

        if not puuid:
            logger.info(f"[{player_id}] Resolving PUUID via Account-v1...")
            try:
                account = await self.api_client.get_account_by_riot_id(
                    player_config.riot_id.game_name,
                    player_config.riot_id.tag_line,
                    player_config.get_region()
                )
                puuid = account.puuid
                await self.storage.set_puuid(
                    player_config.riot_id.game_name,
                    player_config.riot_id.tag_line,
                    player_config.platform,
                    puuid
                )
                logger.info(f"[{player_id}] Resolved PUUID: {puuid}")
            except ApiError as e:
                if e.is_not_found():
                    raise ValueError(f"Player not found: {player_id}")
                raise

        machine = PlayerStateMachine(
            player_config=player_config,
            api_client=self.api_client,
            storage=self.storage,
            confirm_404=self.config.general.confirm_404,
            confirm_404_delay=self.config.general.confirm_404_delay,
            match_v5_enrichment=self.config.general.match_v5_enrichment,
            on_game_end=self._on_game_end_callback,
        )

        machine._state = PlayerStateInfo(
            player_id=player_id,
            riot_id=player_config.riot_id,
            platform=player_config.platform,
            region=player_config.get_region(),
            puuid=puuid,
            state=PlayerState.UNKNOWN,
        )

        await self.storage.save_player_state(machine._state)
        self.machines[player_id] = machine
        logger.info(f"[{player_id}] Added to monitoring")
        return machine

    async def remove_player(self, player_id: str) -> bool:
        """Remove a player from monitoring."""
        if player_id in self.machines:
            del self.machines[player_id]
            await self.storage.delete_player_state(player_id)
            logger.info(f"[{player_id}] Removed from monitoring")
            return True
        return False

    async def check_all(self) -> list[StateTransition]:
        """Check state for all players concurrently."""
        if not self.machines:
            return []

        tasks = [machine.check_state() for machine in self.machines.values()]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        transitions = []
        for i, result in enumerate(results):
            player_id = list(self.machines.keys())[i]
            if isinstance(result, Exception):
                logger.error(f"[{player_id}] Error during state check: {result}")
                transitions.append(StateTransition(
                    player_id=player_id,
                    old_state=PlayerState.UNKNOWN,
                    new_state=PlayerState.UNKNOWN,
                    error=str(result),
                ))
            else:
                transitions.append(result)

        return transitions

    def get_player_state(self, player_id: str) -> Optional[PlayerStateInfo]:
        """Get current state for a player."""
        machine = self.machines.get(player_id)
        return machine.state if machine else None

    def get_all_states(self) -> dict[str, PlayerStateInfo]:
        """Get all player states."""
        return {pid: m.state for pid, m in self.machines.items() if m.state}