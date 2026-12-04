"""
Riot Games API client with async HTTP, rate limiting, and error handling.
"""

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Optional, Dict, Any
from urllib.parse import quote

import httpx
from httpx import Response, TimeoutException, ConnectError

from lolnotifier.config import get_env
from lolnotifier.constants import (
    ACCOUNT_V1_BY_RIOT_ID,
    ACCOUNT_V1_BY_PUUID,
    SPECTATOR_V5_ACTIVE_GAME,
    MATCH_V5_MATCH_BY_ID,
    RIOT_TOKEN_HEADER,
    CONTENT_TYPE_JSON,
    DEFAULT_REQUEST_TIMEOUT,
    DEFAULT_MAX_RETRIES,
    DEFAULT_BACKOFF_BASE,
    DEFAULT_BACKOFF_MAX,
    Platform,
    RegionalCluster,
    CLUSTER_HOSTS,
    PLATFORM_HOSTS,
)
from lolnotifier.models import AccountDto, SpectatorGameInfo, MatchInfo, RateLimitInfo
from lolnotifier.rate_limiter import RateLimiter

logger = logging.getLogger(__name__)


@dataclass
class ApiError(Exception):
    """Riot API error with status code and details."""
    status_code: int
    message: str
    headers: Dict[str, str]
    endpoint: str

    def __str__(self) -> str:
        return f"API Error {self.status_code} on {self.endpoint}: {self.message}"

    def is_rate_limited(self) -> bool:
        return self.status_code == 429

    def is_not_found(self) -> bool:
        return self.status_code == 404

    def is_server_error(self) -> bool:
        return 500 <= self.status_code < 600

    def is_auth_error(self) -> bool:
        return self.status_code in (401, 403)


class RiotApiClient:
    """Async client for Riot Games APIs with rate limiting and retries."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        rate_limiter: Optional[RateLimiter] = None,
        timeout: float = DEFAULT_REQUEST_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_base: float = DEFAULT_BACKOFF_BASE,
        backoff_max: float = DEFAULT_BACKOFF_MAX,
    ):
        self.api_key = api_key or get_env().riot_api_key
        self.rate_limiter = rate_limiter or RateLimiter()
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.backoff_max = backoff_max

        self._client: Optional[httpx.AsyncClient] = None
        self._cluster_clients: Dict[RegionalCluster, httpx.AsyncClient] = {}
        self._platform_clients: Dict[Platform, httpx.AsyncClient] = {}

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or create the default HTTP client."""
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout),
                headers={
                    RIOT_TOKEN_HEADER: self.api_key,
                    "Accept": CONTENT_TYPE_JSON,
                },
            )
        return self._client

    async def _get_cluster_client(self, cluster: RegionalCluster) -> httpx.AsyncClient:
        """Get or create HTTP client for a regional cluster."""
        if cluster not in self._cluster_clients:
            host = CLUSTER_HOSTS[cluster]
            self._cluster_clients[cluster] = httpx.AsyncClient(
                base_url=f"https://{host}",
                timeout=httpx.Timeout(self.timeout),
                headers={
                    RIOT_TOKEN_HEADER: self.api_key,
                    "Accept": CONTENT_TYPE_JSON,
                },
            )
        return self._cluster_clients[cluster]

    async def _get_platform_client(self, platform: Platform) -> httpx.AsyncClient:
        """Get or create HTTP client for a platform."""
        if platform not in self._platform_clients:
            host = PLATFORM_HOSTS[platform]
            self._platform_clients[platform] = httpx.AsyncClient(
                base_url=f"https://{host}",
                timeout=httpx.Timeout(self.timeout),
                headers={
                    RIOT_TOKEN_HEADER: self.api_key,
                    "Accept": CONTENT_TYPE_JSON,
                },
            )
        return self._platform_clients[platform]

    async def close(self) -> None:
        """Close all HTTP clients."""
        if self._client:
            await self._client.aclose()
            self._client = None
        for client in self._cluster_clients.values():
            await client.aclose()
        self._cluster_clients.clear()
        for client in self._platform_clients.values():
            await client.aclose()
        self._platform_clients.clear()

    def _build_backoff(self, attempt: int) -> float:
        """Calculate exponential backoff with jitter."""
        import random
        base = min(self.backoff_base * (2 ** attempt), self.backoff_max)
        jitter = random.uniform(0, base * 0.1)
        return base + jitter

    async def _request_with_retry(
        self,
        client: httpx.AsyncClient,
        method: str,
        path: str,
        **kwargs
    ) -> Response:
        """Make HTTP request with retries and rate limiting."""
        last_error: Optional[Exception] = None

        for attempt in range(self.max_retries + 1):
            # Wait for rate limit slot
            await self.rate_limiter.wait_for_slot()

            try:
                response = await client.request(method, path, **kwargs)

                # Record rate limit info from headers
                self.rate_limiter.record_response(dict(response.headers))

                # Success
                if response.status_code < 400:
                    return response

                # Handle specific error codes
                if response.status_code == 429:
                    # Rate limited - Retry-After handled by rate_limiter
                    retry_after = response.headers.get("Retry-After", "1")
                    wait_time = float(retry_after)
                    logger.warning(f"Rate limited (429), waiting {wait_time}s before retry")
                    await asyncio.sleep(wait_time)
                    continue

                if response.status_code in (401, 403):
                    # Auth error - don't retry
                    raise ApiError(
                        status_code=response.status_code,
                        message=response.text,
                        headers=dict(response.headers),
                        endpoint=path,
                    )

                if response.status_code == 404:
                    # Not found - return response, caller handles it
                    return response

                if 500 <= response.status_code < 600:
                    # Server error - retry
                    last_error = ApiError(
                        status_code=response.status_code,
                        message=response.text,
                        headers=dict(response.headers),
                        endpoint=path,
                    )
                    logger.warning(f"Server error {response.status_code} on {path}, attempt {attempt + 1}/{self.max_retries + 1}")
                else:
                    # Other client errors - don't retry
                    raise ApiError(
                        status_code=response.status_code,
                        message=response.text,
                        headers=dict(response.headers),
                        endpoint=path,
                    )

            except (TimeoutException, ConnectError) as e:
                last_error = e
                logger.warning(f"Network error on {path}: {e}, attempt {attempt + 1}/{self.max_retries + 1}")

            # Wait before retry (except on last attempt)
            if attempt < self.max_retries:
                wait = self._build_backoff(attempt)
                logger.debug(f"Retrying in {wait:.2f}s...")
                await asyncio.sleep(wait)

        # All retries exhausted
        if isinstance(last_error, ApiError):
            raise last_error
        raise ApiError(
            status_code=0,
            message=str(last_error) if last_error else "Max retries exceeded",
            headers={},
            endpoint=path,
        )

    # ============================================================
    # Account-v1 Endpoints
    # ============================================================

    async def get_account_by_riot_id(
        self,
        game_name: str,
        tag_line: str,
        region: RegionalCluster
    ) -> AccountDto:
        """
        Resolve Riot ID to PUUID using Account-v1.
        Uses regional cluster routing.
        """
        # URL encode the game name and tag line
        encoded_name = quote(game_name, safe='')
        encoded_tag = quote(tag_line, safe='')
        path = ACCOUNT_V1_BY_RIOT_ID.format(game_name=encoded_name, tag_line=encoded_tag)

        client = await self._get_cluster_client(region)
        response = await self._request_with_retry(client, "GET", path)

        if response.status_code == 404:
            raise ApiError(
                status_code=404,
                message=f"Riot ID not found: {game_name}#{tag_line}",
                headers=dict(response.headers),
                endpoint=path,
            )

        data = response.json()
        return AccountDto(**data)

    async def get_account_by_puuid(
        self,
        puuid: str,
        region: RegionalCluster
    ) -> AccountDto:
        """Get account info by PUUID."""
        path = ACCOUNT_V1_BY_PUUID.format(puuid=puuid)
        client = await self._get_cluster_client(region)
        response = await self._request_with_retry(client, "GET", path)
        data = response.json()
        return AccountDto(**data)

    # ============================================================
    # Spectator-v5 Endpoints
    # ============================================================

    async def get_active_game(
        self,
        puuid: str,
        platform: Platform
    ) -> Optional[SpectatorGameInfo]:
        """
        Get current game info for a player by PUUID.
        Returns None if player is not in a game (404).
        Raises ApiError for other errors.
        """
        path = SPECTATOR_V5_ACTIVE_GAME.format(encrypted_summoner_id=puuid)
        client = await self._get_platform_client(platform)
        response = await self._request_with_retry(client, "GET", path)

        if response.status_code == 404:
            return None

        data = response.json()
        return SpectatorGameInfo(**data)

    # ============================================================
    # Match-v5 Endpoints
    # ============================================================

    async def get_match_by_id(
        self,
        match_id: str,
        region: RegionalCluster
    ) -> MatchInfo:
        """Get match details by match ID."""
        path = MATCH_V5_MATCH_BY_ID.format(match_id=match_id)
        client = await self._get_cluster_client(region)
        response = await self._request_with_retry(client, "GET", path)
        data = response.json()
        # Extract minimal info we need
        return MatchInfo(
            game_id=data.get("metadata", {}).get("matchId", match_id),
            game_end_timestamp=data.get("info", {}).get("gameEndTimestamp"),
        )

    # ============================================================
    # Utility Methods
    # ============================================================

    def get_rate_limit_stats(self) -> dict:
        """Get current rate limiter statistics."""
        return self.rate_limiter.get_usage_stats()


# Global client instance
_api_client: Optional[RiotApiClient] = None


async def get_api_client() -> RiotApiClient:
    """Get or create global API client instance."""
    global _api_client
    if _api_client is None:
        _api_client = RiotApiClient()
    return _api_client


async def close_api_client() -> None:
    """Close global API client."""
    global _api_client
    if _api_client:
        await _api_client.close()
        _api_client = None