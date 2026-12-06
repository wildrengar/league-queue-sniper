"""
Data models for the application using Pydantic v2.
"""

from datetime import datetime
from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field, field_validator
from pydantic.types import PositiveInt

from lolnotifier.constants import PlayerState, Platform, RegionalCluster


class RiotId(BaseModel):
    """Riot ID with game name and tag line."""
    game_name: str = Field(..., min_length=1, max_length=16)
    tag_line: str = Field(..., min_length=1, max_length=5)

    @field_validator('game_name', 'tag_line')
    @classmethod
    def strip_whitespace(cls, v: str) -> str:
        return v.strip()

    @classmethod
    def parse(cls, riot_id_str: str) -> 'RiotId':
        """Parse 'GameName#TAGLINE' format."""
        if '#' not in riot_id_str:
            raise ValueError(f"Invalid Riot ID format: '{riot_id_str}'. Expected 'GameName#TAGLINE'")
        parts = riot_id_str.split('#', 1)
        return cls(game_name=parts[0], tag_line=parts[1])

    def __str__(self) -> str:
        return f"{self.game_name}#{self.tag_line}"

    def url_encode(self) -> str:
        """URL-encode for API calls (spaces and special chars)."""
        from urllib.parse import quote
        return f"{quote(self.game_name)}#{quote(self.tag_line)}"


class PlayerConfig(BaseModel):
    """Configuration for a monitored player."""
    riot_id: RiotId
    platform: Platform
    # Optional override for regional cluster (auto-derived from platform if not set)
    region: Optional[RegionalCluster] = None

    @property
    def display_name(self) -> str:
        return str(self.riot_id)

    def get_region(self) -> RegionalCluster:
        """Get the regional cluster for this player."""
        if self.region:
            return self.region
        from lolnotifier.constants import PLATFORM_TO_CLUSTER
        return PLATFORM_TO_CLUSTER[self.platform]


class PlayerStateInfo(BaseModel):
    """Runtime state information for a player."""
    player_id: str  # Unique identifier (gameName#tagLine)
    riot_id: RiotId
    platform: Platform
    region: RegionalCluster
    puuid: Optional[str] = None
    state: PlayerState = PlayerState.UNKNOWN
    game_id: Optional[int] = None
    game_start_time: Optional[int] = None  # Unix milliseconds
    game_length: Optional[int] = None  # Seconds
    last_checked: Optional[datetime] = None
    last_state_change: Optional[datetime] = None
    error_count: int = 0
    last_error: Optional[str] = None

    def is_in_game(self) -> bool:
        return self.state == PlayerState.IN_GAME

    def is_idle(self) -> bool:
        return self.state == PlayerState.IDLE

    def get_game_duration_seconds(self) -> Optional[int]:
        """Get current game duration in seconds if in game.

        Prefers game_length from Spectator API (actual elapsed time) over
        calculated duration from game_start_time (game creation time).
        """
        if not self.is_in_game():
            return None
        # game_length from Spectator API is the actual elapsed game time
        if self.game_length is not None and self.game_length > 0:
            return self.game_length
        # Fallback to calculated duration from game_start_time
        if self.game_start_time is not None:
            now_ms = int(datetime.utcnow().timestamp() * 1000)
            return max(0, (now_ms - self.game_start_time) // 1000)
        return None


class SpectatorGameInfo(BaseModel):
    """Response from Spectator-v5 active-games endpoint."""
    game_id: int = Field(alias="gameId")
    game_type: str = Field(alias="gameType")
    game_start_time: int = Field(alias="gameStartTime")
    map_id: int = Field(alias="mapId")
    game_length: int = Field(alias="gameLength")
    platform_id: str = Field(alias="platformId")
    game_mode: str = Field(alias="gameMode")
    game_queue_config_id: int = Field(alias="gameQueueConfigId")
    participants: list[dict] = Field(alias="participants")

    class Config:
        populate_by_name = True


class AccountDto(BaseModel):
    """Response from Account-v1 by-riot-id endpoint."""
    puuid: str
    game_name: str = Field(alias="gameName")
    tag_line: str = Field(alias="tagLine")

    class Config:
        populate_by_name = True


class MatchInfo(BaseModel):
    """Minimal match info from Match-v5 for game end timestamp."""
    game_end_timestamp: Optional[int] = Field(default=None, alias="gameEndTimestamp")
    game_id: str = Field(alias="gameId")

    class Config:
        populate_by_name = True


class GameEndEvent(BaseModel):
    """Event emitted when a game ends."""
    player_id: str
    riot_id: RiotId
    platform: Platform
    detected_at: datetime
    game_id: int
    game_start_time: int
    game_length: int
    game_end_timestamp: Optional[int] = None  # From Match-v5 if enrichment enabled
    detection_delay_seconds: Optional[float] = None  # Calculated if game_end_timestamp available

    def calculate_delay(self) -> Optional[float]:
        """Calculate delay between actual game end and detection."""
        if self.game_end_timestamp is not None:
            actual_end_ms = self.game_end_timestamp
            detected_ms = int(self.detected_at.timestamp() * 1000)
            self.detection_delay_seconds = max(0, (detected_ms - actual_end_ms) / 1000)
            return self.detection_delay_seconds
        return None


class RateLimitInfo(BaseModel):
    """Parsed rate limit information from response headers."""
    app_limit_per_sec: int = 20
    app_limit_per_2min: int = 100
    app_count_per_sec: int = 0
    app_count_per_2min: int = 0
    method_limit_per_sec: Optional[int] = None
    method_limit_per_2min: Optional[int] = None
    method_count_per_sec: int = 0
    method_count_per_2min: int = 0
    retry_after: Optional[int] = None

    @classmethod
    def from_headers(cls, headers: dict[str, str]) -> 'RateLimitInfo':
        """Parse rate limit headers from Riot API response."""
        info = cls()

        # Normalize headers to lowercase for case-insensitive lookup
        normalized_headers = {k.lower(): v for k, v in headers.items()}

        def get_header(key: str) -> str:
            return normalized_headers.get(key.lower(), "")

        # Parse X-App-Rate-Limit (format: "100:120,20:1")
        app_limit = get_header("X-App-Rate-Limit")
        if app_limit:
            for window in app_limit.split(','):
                if ':' in window:
                    limit_str, seconds_str = window.split(':')
                    try:
                        limit = int(limit_str)
                        seconds = int(seconds_str)
                        if seconds == 1:
                            info.app_limit_per_sec = limit
                        elif seconds == 120:
                            info.app_limit_per_2min = limit
                    except ValueError:
                        pass

        # Parse X-App-Rate-Limit-Count
        app_count = get_header("X-App-Rate-Limit-Count")
        if app_count:
            for window in app_count.split(','):
                if ':' in window:
                    count_str, seconds_str = window.split(':')
                    try:
                        count = int(count_str)
                        seconds = int(seconds_str)
                        if seconds == 1:
                            info.app_count_per_sec = count
                        elif seconds == 120:
                            info.app_count_per_2min = count
                    except ValueError:
                        pass

        # Parse method limits (optional)
        method_limit = get_header("X-Method-Rate-Limit")
        if method_limit:
            for window in method_limit.split(','):
                if ':' in window:
                    limit_str, seconds_str = window.split(':')
                    try:
                        limit = int(limit_str)
                        seconds = int(seconds_str)
                        if seconds == 1:
                            info.method_limit_per_sec = limit
                        elif seconds == 120:
                            info.method_limit_per_2min = limit
                    except ValueError:
                        pass

        method_count = get_header("X-Method-Rate-Limit-Count")
        if method_count:
            for window in method_count.split(','):
                if ':' in window:
                    count_str, seconds_str = window.split(':')
                    try:
                        count = int(count_str)
                        seconds = int(seconds_str)
                        if seconds == 1:
                            info.method_count_per_sec = count
                        elif seconds == 120:
                            info.method_count_per_2min = count
                    except ValueError:
                        pass

        # Retry-After
        retry_after = get_header("Retry-After")
        if retry_after:
            try:
                info.retry_after = int(retry_after)
            except ValueError:
                pass

        return info


class SchedulerStats(BaseModel):
    """Scheduler statistics for monitoring."""
    total_players: int = 0
    idle_players: int = 0
    in_game_players: int = 0
    unknown_players: int = 0
    requests_per_second: float = 0.0
    rate_limit_usage_pct: float = 0.0
    interval_degraded: bool = False
    effective_idle_interval: int = 45
    effective_in_game_interval: int = 8
    last_updated: datetime = Field(default_factory=datetime.utcnow)