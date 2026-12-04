"""
Unit tests for player state machine.
"""

import asyncio
import pytest
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

from lolnotifier.state_machine import PlayerStateMachine, StateMachineManager, StateTransition
from lolnotifier.models import PlayerConfig, PlayerStateInfo, SpectatorGameInfo, GameEndEvent, PlayerState, RiotId
from lolnotifier.riot_api import ApiError, RiotApiClient
from lolnotifier.storage import Storage
from lolnotifier.constants import PlayerState, Platform, RegionalCluster


def create_mock_state(riot_id_str="TestPlayer#TAG", state=PlayerState.UNKNOWN, game_id=None, game_start_time=None, game_length=None):
    """Create a mock PlayerStateInfo with valid data."""
    riot_id = RiotId.parse(riot_id_str)
    return PlayerStateInfo(
        player_id=riot_id_str,
        riot_id=riot_id,
        platform=Platform.LA2,
        region=RegionalCluster.AMERICAS,
        puuid="test-puuid",
        state=state,
        game_id=game_id,
        game_start_time=game_start_time,
        game_length=game_length,
    )


class TestPlayerStateMachine:
    """Tests for PlayerStateMachine."""

    @pytest.fixture
    def mock_api_client(self):
        client = AsyncMock(spec=RiotApiClient)
        return client

    @pytest.fixture
    def mock_storage(self):
        storage = AsyncMock(spec=Storage)
        storage.get_puuid = AsyncMock(return_value="test-puuid")
        storage.set_puuid = AsyncMock()
        storage.save_player_state = AsyncMock()
        storage.load_player_state = AsyncMock(return_value=None)
        storage.save_game_end_event = AsyncMock(return_value=1)
        return storage

    @pytest.fixture
    def player_config(self):
        return PlayerConfig(
            riot_id=RiotId.parse("TestPlayer#TAG"),
            platform=Platform.LA2,
        )

    @pytest.fixture
    def state_machine(self, player_config, mock_api_client, mock_storage):
        return PlayerStateMachine(
            player_config=player_config,
            api_client=mock_api_client,
            storage=mock_storage,
            confirm_404=True,
            confirm_404_delay=0.1,  # Fast for tests
            match_v5_enrichment=False,
        )

    @pytest.mark.asyncio
    async def test_initial_state_unknown(self, state_machine):
        await state_machine.initialize()
        assert state_machine.current_state == PlayerState.UNKNOWN

    @pytest.mark.asyncio
    async def test_transition_unknown_to_idle(self, state_machine, mock_api_client):
        await state_machine.initialize()

        # API returns 404 (not in game)
        mock_api_client.get_active_game.return_value = None

        transition = await state_machine.check_state()

        assert transition.old_state == PlayerState.UNKNOWN
        assert transition.new_state == PlayerState.IDLE
        assert transition.game_end_event is None

    @pytest.mark.asyncio
    async def test_transition_idle_to_in_game(self, state_machine, mock_api_client):
        await state_machine.initialize()

        # First check: 404 -> IDLE
        mock_api_client.get_active_game.return_value = None
        await state_machine.check_state()

        # Second check: 200 -> IN_GAME
        game_info = SpectatorGameInfo(
            gameId=12345,
            gameType="MATCHED_GAME",
            gameStartTime=int(datetime.utcnow().timestamp() * 1000),
            mapId=11,
            gameLength=1800,
            platformId="LA2",
            gameMode="CLASSIC",
            gameQueueConfigId=420,
            participants=[{"puuid": "test-puuid"}],
        )
        mock_api_client.get_active_game.return_value = game_info

        transition = await state_machine.check_state()

        assert transition.old_state == PlayerState.IDLE
        assert transition.new_state == PlayerState.IN_GAME
        assert state_machine._state.game_id == 12345

    @pytest.mark.asyncio
    async def test_transition_in_game_to_idle_with_confirmation(self, state_machine, mock_api_client):
        await state_machine.initialize()

        # Start in game
        game_info = SpectatorGameInfo(
            gameId=12345,
            gameType="MATCHED_GAME",
            gameStartTime=int(datetime.utcnow().timestamp() * 1000),
            mapId=11,
            gameLength=1800,
            platformId="LA2",
            gameMode="CLASSIC",
            gameQueueConfigId=420,
            participants=[{"puuid": "test-puuid"}],
        )
        mock_api_client.get_active_game.return_value = game_info
        await state_machine.check_state()

        # First 404 - should NOT transition yet (confirmation pending)
        mock_api_client.get_active_game.return_value = None
        transition1 = await state_machine.check_state()

        assert transition1.new_state == PlayerState.IN_GAME  # Still in game
        assert state_machine._pending_404_confirmation is True

        # Second 404 - should confirm and transition
        transition2 = await state_machine.check_state()

        assert transition2.old_state == PlayerState.IN_GAME
        assert transition2.new_state == PlayerState.IDLE
        assert transition2.game_end_event is not None
        assert state_machine._pending_404_confirmation is False

    @pytest.mark.asyncio
    async def test_transition_in_game_to_idle_without_confirmation(self, state_machine, mock_api_client):
        state_machine.confirm_404 = False
        await state_machine.initialize()

        # Start in game
        game_info = SpectatorGameInfo(
            gameId=12345,
            gameType="MATCHED_GAME",
            gameStartTime=int(datetime.utcnow().timestamp() * 1000),
            mapId=11,
            gameLength=1800,
            platformId="LA2",
            gameMode="CLASSIC",
            gameQueueConfigId=420,
            participants=[{"puuid": "test-puuid"}],
        )
        mock_api_client.get_active_game.return_value = game_info
        await state_machine.check_state()

        # 404 - immediate transition
        mock_api_client.get_active_game.return_value = None
        transition = await state_machine.check_state()

        assert transition.new_state == PlayerState.IDLE
        assert transition.game_end_event is not None

    @pytest.mark.asyncio
    async def test_5xx_error_does_not_change_state(self, state_machine, mock_api_client):
        await state_machine.initialize()

        # Set initial state to IN_GAME
        game_info = SpectatorGameInfo(
            gameId=12345,
            gameType="MATCHED_GAME",
            gameStartTime=int(datetime.utcnow().timestamp() * 1000),
            mapId=11,
            gameLength=1800,
            platformId="LA2",
            gameMode="CLASSIC",
            gameQueueConfigId=420,
            participants=[{"puuid": "test-puuid"}],
        )
        mock_api_client.get_active_game.return_value = game_info
        await state_machine.check_state()

        # 500 error - state should remain IN_GAME
        mock_api_client.get_active_game.side_effect = ApiError(
            status_code=500,
            message="Internal Server Error",
            headers={},
            endpoint="/test",
        )

        transition = await state_machine.check_state()

        assert transition.new_state == PlayerState.IN_GAME
        assert transition.error is not None
        assert state_machine._state.error_count == 1

    @pytest.mark.asyncio
    async def test_429_error_does_not_change_state(self, state_machine, mock_api_client):
        await state_machine.initialize()

        game_info = SpectatorGameInfo(
            gameId=12345,
            gameType="MATCHED_GAME",
            gameStartTime=int(datetime.utcnow().timestamp() * 1000),
            mapId=11,
            gameLength=1800,
            platformId="LA2",
            gameMode="CLASSIC",
            gameQueueConfigId=420,
            participants=[{"puuid": "test-puuid"}],
        )
        mock_api_client.get_active_game.return_value = game_info
        await state_machine.check_state()

        # 429 error
        mock_api_client.get_active_game.side_effect = ApiError(
            status_code=429,
            message="Rate Limited",
            headers={"Retry-After": "1"},
            endpoint="/test",
        )

        transition = await state_machine.check_state()

        assert transition.new_state == PlayerState.IN_GAME
        assert state_machine._state.error_count == 1

    @pytest.mark.asyncio
    async def test_game_id_change_triggers_event(self, state_machine, mock_api_client):
        await state_machine.initialize()

        # First game
        game_info1 = SpectatorGameInfo(
            gameId=11111,
            gameType="MATCHED_GAME",
            gameStartTime=int(datetime.utcnow().timestamp() * 1000),
            mapId=11,
            gameLength=1800,
            platformId="LA2",
            gameMode="CLASSIC",
            gameQueueConfigId=420,
            participants=[{"puuid": "test-puuid"}],
        )
        mock_api_client.get_active_game.return_value = game_info1
        await state_machine.check_state()

        # New game (different gameId) without going through IDLE
        game_info2 = SpectatorGameInfo(
            gameId=22222,
            gameType="MATCHED_GAME",
            gameStartTime=int(datetime.utcnow().timestamp() * 1000),
            mapId=11,
            gameLength=60,
            platformId="LA2",
            gameMode="CLASSIC",
            gameQueueConfigId=420,
            participants=[{"puuid": "test-puuid"}],
        )
        mock_api_client.get_active_game.return_value = game_info2
        transition = await state_machine.check_state()

        # Should have created game end event for old game
        assert transition.game_end_event is not None
        assert transition.game_end_event.game_id == 11111
        assert state_machine._state.game_id == 22222

    @pytest.mark.asyncio
    async def test_timeout_error_does_not_change_state(self, state_machine, mock_api_client):
        await state_machine.initialize()

        game_info = SpectatorGameInfo(
            gameId=12345,
            gameType="MATCHED_GAME",
            gameStartTime=int(datetime.utcnow().timestamp() * 1000),
            mapId=11,
            gameLength=1800,
            platformId="LA2",
            gameMode="CLASSIC",
            gameQueueConfigId=420,
            participants=[{"puuid": "test-puuid"}],
        )
        mock_api_client.get_active_game.return_value = game_info
        await state_machine.check_state()

        # Timeout error
        import httpx
        mock_api_client.get_active_game.side_effect = httpx.TimeoutException("Timeout")

        transition = await state_machine.check_state()

        assert transition.new_state == PlayerState.IN_GAME
        assert state_machine._state.error_count == 1


class TestStateMachineManager:
    """Tests for StateMachineManager."""

    @pytest.fixture
    def mock_api_client(self):
        return AsyncMock(spec=RiotApiClient)

    @pytest.fixture
    def mock_storage(self):
        storage = AsyncMock(spec=Storage)
        # Return None by default to force API call for PUUID resolution
        storage.get_puuid = AsyncMock(return_value=None)
        storage.set_puuid = AsyncMock()
        storage.save_player_state = AsyncMock()
        storage.load_player_state = AsyncMock(return_value=None)
        return storage

    @pytest.fixture
    def manager(self, mock_api_client, mock_storage):
        return StateMachineManager(
            api_client=mock_api_client,
            storage=mock_storage,
        )

    @pytest.mark.asyncio
    async def test_add_player_resolves_puuid(self, manager, mock_api_client, mock_storage):
        from lolnotifier.models import AccountDto

        mock_api_client.get_account_by_riot_id.return_value = AccountDto(
            puuid="resolved-puuid",
            game_name="TestPlayer",
            tag_line="TAG",
        )

        player_config = PlayerConfig(
            riot_id=RiotId.parse("TestPlayer#TAG"),
            platform=Platform.LA2,
        )

        machine = await manager.add_player(player_config)

        assert machine._state.puuid == "resolved-puuid"
        mock_storage.set_puuid.assert_called_once()

    @pytest.mark.asyncio
    async def test_add_player_uses_cached_puuid(self, manager, mock_storage):
        mock_storage.get_puuid.return_value = "cached-puuid"

        player_config = PlayerConfig(
            riot_id=RiotId.parse("TestPlayer#TAG"),
            platform=Platform.LA2,
        )

        machine = await manager.add_player(player_config)

        assert machine._state.puuid == "cached-puuid"
        # Should not call API
        mock_storage.set_puuid.assert_not_called()

    @pytest.mark.asyncio
    async def test_add_player_not_found(self, manager, mock_api_client):
        mock_api_client.get_account_by_riot_id.side_effect = ApiError(
            status_code=404,
            message="Not found",
            headers={},
            endpoint="/test",
        )

        player_config = PlayerConfig(
            riot_id=RiotId.parse("NonExistent#TAG"),
            platform=Platform.LA2,
        )

        with pytest.raises(ValueError, match="Player not found"):
            await manager.add_player(player_config)

    @pytest.mark.asyncio
    async def test_remove_player(self, manager, mock_storage):
        player_config = PlayerConfig(
            riot_id=RiotId.parse("TestPlayer#TAG"),
            platform=Platform.LA2,
        )
        mock_storage.get_puuid.return_value = "test-puuid"

        await manager.add_player(player_config)
        result = await manager.remove_player("TestPlayer#TAG")

        assert result is True
        assert "TestPlayer#TAG" not in manager.machines
        mock_storage.delete_player_state.assert_called_once_with("TestPlayer#TAG")

    @pytest.mark.asyncio
    async def test_check_all(self, manager, mock_api_client, mock_storage):
        mock_storage.get_puuid.return_value = "test-puuid"

        # Add two players
        for i in range(2):
            player_config = PlayerConfig(
                riot_id=RiotId.parse(f"Player{i}#TAG"),
                platform=Platform.LA2,
            )
            await manager.add_player(player_config)

        # Mock API responses
        mock_api_client.get_active_game.return_value = None

        transitions = await manager.check_all()

        assert len(transitions) == 2
        mock_api_client.get_active_game.assert_called()