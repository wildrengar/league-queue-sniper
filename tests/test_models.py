"""
Unit tests for data models.
"""

import pytest
from datetime import datetime
from freezegun import freeze_time

from lolnotifier.models import (
    RiotId, PlayerConfig, PlayerStateInfo, GameEndEvent,
    RateLimitInfo, PlayerState, SpectatorGameInfo, AccountDto
)
from lolnotifier.constants import Platform, RegionalCluster


class TestRiotId:
    """Tests for RiotId model."""

    def test_parse_valid(self):
        riot_id = RiotId.parse("PlayerName#TAG")
        assert riot_id.game_name == "PlayerName"
        assert riot_id.tag_line == "TAG"

    def test_parse_with_spaces(self):
        # Internal spaces are preserved, leading/trailing stripped
        # Tag line max 5 chars
        riot_id = RiotId.parse("Player Name#TAG L")
        assert riot_id.game_name == "Player Name"
        assert riot_id.tag_line == "TAG L"

    def test_parse_invalid_no_hash(self):
        with pytest.raises(ValueError, match="Invalid Riot ID format"):
            RiotId.parse("PlayerName")

    def test_parse_invalid_empty(self):
        with pytest.raises(ValueError):
            RiotId.parse("#TAG")

    def test_str_representation(self):
        riot_id = RiotId(game_name="Player", tag_line="TAG")
        assert str(riot_id) == "Player#TAG"

    def test_url_encode(self):
        riot_id = RiotId(game_name="Player Name", tag_line="TAG")
        encoded = riot_id.url_encode()
        # The # separator is preserved, special chars in name/tag are encoded
        assert "Player%20Name" in encoded
        assert encoded == "Player%20Name#TAG"


class TestPlayerConfig:
    """Tests for PlayerConfig model."""

    def test_create_with_platform(self):
        riot_id = RiotId.parse("Player#TAG")
        config = PlayerConfig(riot_id=riot_id, platform=Platform.LA2)
        assert config.platform == Platform.LA2
        assert config.get_region() == RegionalCluster.AMERICAS

    def test_display_name(self):
        riot_id = RiotId.parse("Player#TAG")
        config = PlayerConfig(riot_id=riot_id, platform=Platform.LA2)
        assert config.display_name == "Player#TAG"


class TestPlayerStateInfo:
    """Tests for PlayerStateInfo model."""

    def test_is_in_game(self):
        state = PlayerStateInfo(
            player_id="Test#TAG",
            riot_id=RiotId.parse("Test#TAG"),
            platform=Platform.LA2,
            region=RegionalCluster.AMERICAS,
            state=PlayerState.IN_GAME,
        )
        assert state.is_in_game() is True
        assert state.is_idle() is False

    def test_is_idle(self):
        state = PlayerStateInfo(
            player_id="Test#TAG",
            riot_id=RiotId.parse("Test#TAG"),
            platform=Platform.LA2,
            region=RegionalCluster.AMERICAS,
            state=PlayerState.IDLE,
        )
        assert state.is_idle() is True

    @freeze_time("2024-01-01 12:00:00")
    def test_get_game_duration(self):
        # Game started 5 minutes ago
        start_time = int((datetime(2024, 1, 1, 11, 55).timestamp() * 1000))
        state = PlayerStateInfo(
            player_id="Test#TAG",
            riot_id=RiotId.parse("Test#TAG"),
            platform=Platform.LA2,
            region=RegionalCluster.AMERICAS,
            state=PlayerState.IN_GAME,
            game_start_time=start_time,
        )
        duration = state.get_game_duration_seconds()
        assert duration == 300  # 5 minutes

    def test_get_game_duration_idle(self):
        state = PlayerStateInfo(
            player_id="Test#TAG",
            riot_id=RiotId.parse("Test#TAG"),
            platform=Platform.LA2,
            region=RegionalCluster.AMERICAS,
            state=PlayerState.IDLE,
        )
        assert state.get_game_duration_seconds() is None


class TestGameEndEvent:
    """Tests for GameEndEvent model."""

    @freeze_time("2024-01-01 12:00:00")
    def test_calculate_delay(self):
        event = GameEndEvent(
            player_id="Test#TAG",
            riot_id=RiotId.parse("Test#TAG"),
            platform=Platform.LA2,
            detected_at=datetime(2024, 1, 1, 12, 0, 30),  # 30 seconds after game end
            game_id=12345,
            game_start_time=0,
            game_length=1800,
            game_end_timestamp=1704110400000,  # 2024-01-01 12:00:00 UTC in ms
        )
        delay = event.calculate_delay()
        assert delay == 30.0

    def test_calculate_delay_none(self):
        event = GameEndEvent(
            player_id="Test#TAG",
            riot_id=RiotId.parse("Test#TAG"),
            platform=Platform.LA2,
            detected_at=datetime.utcnow(),
            game_id=12345,
            game_start_time=0,
            game_length=1800,
        )
        assert event.calculate_delay() is None


class TestRateLimitInfo:
    """Tests for RateLimitInfo parsing."""

    def test_parse_app_headers(self):
        headers = {
            "X-App-Rate-Limit": "100:120,20:1",
            "X-App-Rate-Limit-Count": "50:120,10:1",
        }
        info = RateLimitInfo.from_headers(headers)
        assert info.app_limit_per_2min == 100
        assert info.app_limit_per_sec == 20
        assert info.app_count_per_2min == 50
        assert info.app_count_per_sec == 10

    def test_parse_method_headers(self):
        headers = {
            "X-Method-Rate-Limit": "10:1,100:120",
            "X-Method-Rate-Limit-Count": "5:1,50:120",
        }
        info = RateLimitInfo.from_headers(headers)
        assert info.method_limit_per_sec == 10
        assert info.method_limit_per_2min == 100
        assert info.method_count_per_sec == 5
        assert info.method_count_per_2min == 50

    def test_parse_retry_after(self):
        headers = {"Retry-After": "5"}
        info = RateLimitInfo.from_headers(headers)
        assert info.retry_after == 5

    def test_missing_headers(self):
        info = RateLimitInfo.from_headers({})
        assert info.app_limit_per_sec == 20  # defaults
        assert info.app_limit_per_2min == 100


class TestSpectatorGameInfo:
    """Tests for SpectatorGameInfo model."""

    def test_parse_response(self):
        data = {
            "gameId": 1234567890,
            "gameType": "MATCHED_GAME",
            "gameStartTime": 1704110400000,
            "mapId": 11,
            "gameLength": 1800,
            "platformId": "LA2",
            "gameMode": "CLASSIC",
            "gameQueueConfigId": 420,
            "participants": [{"puuid": "test-puuid"}],
        }
        game = SpectatorGameInfo(**data)
        assert game.game_id == 1234567890
        assert game.game_length == 1800
        assert game.game_start_time == 1704110400000


class TestAccountDto:
    """Tests for AccountDto model."""

    def test_parse_response(self):
        data = {
            "puuid": "test-puuid-123",
            "gameName": "PlayerName",
            "tagLine": "TAG",
        }
        account = AccountDto(**data)
        assert account.puuid == "test-puuid-123"
        assert account.game_name == "PlayerName"
        assert account.tag_line == "TAG"