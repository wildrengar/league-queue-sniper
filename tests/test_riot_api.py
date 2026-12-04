"""
Unit tests for Riot API client using respx for HTTP mocking.
"""

import pytest
import respx
import httpx
from httpx import Response

from lolnotifier.riot_api import RiotApiClient, ApiError
from lolnotifier.models import AccountDto, SpectatorGameInfo, MatchInfo
from lolnotifier.constants import Platform, RegionalCluster


class TestRiotApiClient:
    """Tests for RiotApiClient with respx HTTP mocking."""

    @pytest.fixture
    def api_client(self):
        """Create API client."""
        return RiotApiClient(
            api_key="test-key",
            timeout=5.0,
            max_retries=2,
        )

    @pytest.mark.asyncio
    @respx.mock
    async def test_get_account_by_riot_id_success(self, api_client):
        """Test successful account lookup."""
        respx.get("https://americas.api.riotgames.com/riot/account/v1/accounts/by-riot-id/TestPlayer/TAG").mock(
            return_value=Response(
                200,
                json={
                    "puuid": "test-puuid-123",
                    "gameName": "TestPlayer",
                    "tagLine": "TAG",
                },
                headers={
                    "X-App-Rate-Limit": "100:120,20:1",
                    "X-App-Rate-Limit-Count": "1:120,1:1",
                }
            )
        )

        account = await api_client.get_account_by_riot_id(
            "TestPlayer", "TAG", RegionalCluster.AMERICAS
        )

        assert isinstance(account, AccountDto)
        assert account.puuid == "test-puuid-123"
        assert account.game_name == "TestPlayer"

    @pytest.mark.asyncio
    @respx.mock
    async def test_get_account_by_riot_id_not_found(self, api_client):
        """Test 404 response for account lookup."""
        respx.get("https://americas.api.riotgames.com/riot/account/v1/accounts/by-riot-id/NonExistent/TAG").mock(
            return_value=Response(
                404,
                json={"status": {"message": "Not Found", "status_code": 404}},
                headers={}
            )
        )

        with pytest.raises(ApiError) as exc_info:
            await api_client.get_account_by_riot_id(
                "NonExistent", "TAG", RegionalCluster.AMERICAS
            )

        assert exc_info.value.status_code == 404
        assert exc_info.value.is_not_found()

    @pytest.mark.asyncio
    @respx.mock
    async def test_get_account_by_riot_id_auth_error(self, api_client):
        """Test 401/403 auth errors."""
        respx.get("https://americas.api.riotgames.com/riot/account/v1/accounts/by-riot-id/TestPlayer/TAG").mock(
            return_value=Response(
                403,
                json={"status": {"message": "Forbidden", "status_code": 403}},
                headers={}
            )
        )

        with pytest.raises(ApiError) as exc_info:
            await api_client.get_account_by_riot_id(
                "TestPlayer", "TAG", RegionalCluster.AMERICAS
            )

        assert exc_info.value.status_code == 403
        assert exc_info.value.is_auth_error()

    @pytest.mark.asyncio
    @respx.mock
    async def test_get_active_game_success(self, api_client):
        """Test successful active game lookup."""
        respx.get("https://la2.api.riotgames.com/lol/spectator/v5/active-games/by-summoner/test-puuid").mock(
            return_value=Response(
                200,
                json={
                    "gameId": 1234567890,
                    "gameType": "MATCHED_GAME",
                    "gameStartTime": 1704110400000,
                    "mapId": 11,
                    "gameLength": 1800,
                    "platformId": "LA2",
                    "gameMode": "CLASSIC",
                    "gameQueueConfigId": 420,
                    "participants": [{"puuid": "test-puuid"}],
                },
                headers={
                    "X-App-Rate-Limit": "100:120,20:1",
                    "X-App-Rate-Limit-Count": "1:120,1:1",
                }
            )
        )

        game = await api_client.get_active_game("test-puuid", Platform.LA2)

        assert isinstance(game, SpectatorGameInfo)
        assert game.game_id == 1234567890
        assert game.game_length == 1800

    @pytest.mark.asyncio
    @respx.mock
    async def test_get_active_game_not_in_game(self, api_client):
        """Test 404 when player not in game."""
        respx.get("https://la2.api.riotgames.com/lol/spectator/v5/active-games/by-summoner/test-puuid").mock(
            return_value=Response(
                404,
                json={"status": {"message": "Not Found", "status_code": 404}},
                headers={}
            )
        )

        game = await api_client.get_active_game("test-puuid", Platform.LA2)

        assert game is None

    @pytest.mark.asyncio
    @respx.mock
    async def test_get_active_game_server_error_retry(self, api_client):
        """Test retry on 5xx errors."""
        route = respx.get("https://la2.api.riotgames.com/lol/spectator/v5/active-games/by-summoner/test-puuid")
        route.mock(side_effect=[
            Response(500, json={}, headers={}),
            Response(500, json={}, headers={}),
            Response(
                200,
                json={
                    "gameId": 12345,
                    "gameType": "MATCHED_GAME",
                    "gameStartTime": 1704110400000,
                    "mapId": 11,
                    "gameLength": 1800,
                    "platformId": "LA2",
                    "gameMode": "CLASSIC",
                    "gameQueueConfigId": 420,
                    "participants": [],
                },
                headers={}
            ),
        ])

        game = await api_client.get_active_game("test-puuid", Platform.LA2)

        assert game is not None
        assert game.game_id == 12345
        assert route.call_count == 3

    @pytest.mark.asyncio
    @respx.mock
    async def test_get_active_game_max_retries_exceeded(self, api_client):
        """Test max retries exceeded on persistent 5xx."""
        respx.get("https://la2.api.riotgames.com/lol/spectator/v5/active-games/by-summoner/test-puuid").mock(
            return_value=Response(500, json={}, headers={})
        )

        with pytest.raises(ApiError) as exc_info:
            await api_client.get_active_game("test-puuid", Platform.LA2)

        assert exc_info.value.status_code == 500

    @pytest.mark.asyncio
    @respx.mock
    async def test_get_match_by_id_success(self, api_client):
        """Test successful match lookup."""
        # Match-v5 uses regional routing
        respx.get("https://americas.api.riotgames.com/lol/match/v5/matches/NA1_1234567890").mock(
            return_value=Response(
                200,
                json={
                    "metadata": {"matchId": "NA1_1234567890"},
                    "info": {"gameEndTimestamp": 1704112200000},
                },
                headers={}
            )
        )

        match = await api_client.get_match_by_id("NA1_1234567890", RegionalCluster.AMERICAS)

        assert isinstance(match, MatchInfo)
        assert match.game_id == "NA1_1234567890"
        assert match.game_end_timestamp == 1704112200000

    @pytest.mark.asyncio
    @respx.mock
    async def test_rate_limit_headers_parsed(self, api_client):
        """Test that rate limit headers are parsed and stored."""
        # Only set app limits, not method limits, to avoid confusion
        respx.get("https://americas.api.riotgames.com/riot/account/v1/accounts/by-riot-id/Test/TAG").mock(
            return_value=Response(
                200,
                json={"puuid": "test", "gameName": "Test", "tagLine": "TAG"},
                headers={
                    "X-App-Rate-Limit": "200:120,50:1",
                    "X-App-Rate-Limit-Count": "10:120,5:1",
                }
            )
        )

        await api_client.get_account_by_riot_id("Test", "TAG", RegionalCluster.AMERICAS)

        stats = api_client.get_rate_limit_stats()

        # App limits should be updated from headers with safety margin
        assert stats["app_per_sec"]["limit"] == 45  # 50 * 0.9
        assert stats["app_per_2min"]["limit"] == 180  # 200 * 0.9

    @pytest.mark.asyncio
    @respx.mock
    async def test_429_triggers_global_pause(self, api_client):
        """Test that 429 with Retry-After pauses all requests."""
        route = respx.get("https://americas.api.riotgames.com/riot/account/v1/accounts/by-riot-id/Test/TAG")
        route.mock(side_effect=[
            Response(429, json={}, headers={"Retry-After": "1"}),
            Response(
                200,
                json={"puuid": "test", "gameName": "Test", "tagLine": "TAG"},
                headers={}
            ),
        ])

        # This should handle the 429 internally and retry
        account = await api_client.get_account_by_riot_id("Test", "TAG", RegionalCluster.AMERICAS)

        assert account.puuid == "test"
        assert route.call_count == 2


class TestApiError:
    """Tests for ApiError exception."""

    def test_is_rate_limited(self):
        error = ApiError(429, "Rate Limited", {}, "/test")
        assert error.is_rate_limited() is True

        error = ApiError(500, "Server Error", {}, "/test")
        assert error.is_rate_limited() is False

    def test_is_not_found(self):
        error = ApiError(404, "Not Found", {}, "/test")
        assert error.is_not_found() is True

    def test_is_server_error(self):
        error = ApiError(500, "Server Error", {}, "/test")
        assert error.is_server_error() is True

        error = ApiError(503, "Unavailable", {}, "/test")
        assert error.is_server_error() is True

        error = ApiError(404, "Not Found", {}, "/test")
        assert error.is_server_error() is False

    def test_is_auth_error(self):
        error = ApiError(401, "Unauthorized", {}, "/test")
        assert error.is_auth_error() is True

        error = ApiError(403, "Forbidden", {}, "/test")
        assert error.is_auth_error() is True

        error = ApiError(404, "Not Found", {}, "/test")
        assert error.is_auth_error() is False