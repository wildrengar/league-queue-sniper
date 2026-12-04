"""
Configuration loading from TOML file and environment variables.
"""

import os
import sys
from pathlib import Path
from typing import Optional

# Use tomllib (built-in) for Python 3.11+, tomli for older versions
if sys.version_info >= (3, 11):
    import tomllib as tomli
else:
    import tomli
import tomli_w

from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from lolnotifier.models import PlayerConfig
from lolnotifier.constants import Platform, RegionalCluster


class GeneralSettings(BaseModel):
    default_platform: Platform = Platform.LA2
    max_players: int = 20
    confirm_404: bool = True
    confirm_404_delay: float = 0.1  # Seconds to wait before confirming 404 (0 = instant)
    match_v5_enrichment: bool = False
    log_level: str = "INFO"
    log_file: str = "lolnotifier.log"


class SchedulerSettings(BaseModel):
    idle_interval: int = 45
    in_game_interval: int = 8
    early_game_interval: int = 20
    early_game_threshold: int = 720
    # Late game (after this threshold, check more frequently)
    late_game_threshold: int = 1500
    # Minimum interval for late-game players (seconds)
    late_game_interval: int = 4
    # Enable dynamic budget allocation based on player count
    dynamic_budget: bool = True
    # Minimum total in-game players to trigger dynamic scaling
    min_players_for_dynamic: int = 5
    safety_margin: float = 0.1
    max_retries: int = 3
    request_timeout: float = 5.0


class NotificationSettings(BaseModel):
    desktop_enabled: bool = True
    sound_enabled: bool = False
    sound_file: str = ""
    discord_enabled: bool = False


class WebUISettings(BaseModel):
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 8080


class Settings(BaseModel):
    """Complete application settings from config.toml"""
    general: GeneralSettings = Field(default_factory=GeneralSettings)
    scheduler: SchedulerSettings = Field(default_factory=SchedulerSettings)
    notifications: NotificationSettings = Field(default_factory=NotificationSettings)
    web_ui: WebUISettings = Field(default_factory=WebUISettings)
    players: list[PlayerConfig] = Field(default_factory=list)


class EnvSettings(BaseSettings):
    """Settings loaded from environment variables (.env file)"""
    riot_api_key: str = Field(..., validation_alias="RIOT_API_KEY")
    discord_webhook_url: Optional[str] = Field(default=None, validation_alias="DISCORD_WEBHOOK_URL")

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )


def load_config(config_path: Optional[str] = None) -> Settings:
    """
    Load configuration from config.toml with defaults.
    If config_path is None, looks for config.toml in current directory.
    """
    if config_path is None:
        config_path = "config.toml"

    path = Path(config_path)
    if not path.exists():
        # Return defaults if no config file
        return Settings()

    with open(path, "rb") as f:
        if sys.version_info >= (3, 11):
            import tomllib
            data = tomllib.load(f)
        else:
            data = tomli.load(f)

    # Convert players list to PlayerConfig objects
    players_data = data.get("players", [])
    players = []
    for p in players_data:
        if isinstance(p, dict):
            riot_id_str = p.get("riot_id", "")
            platform_str = p.get("platform", "la2")
            region_str = p.get("region")

            # Parse Riot ID
            from lolnotifier.models import RiotId
            riot_id = RiotId.parse(riot_id_str)

            platform = Platform(platform_str.lower())
            region = RegionalCluster(region_str.lower()) if region_str else None

            players.append(PlayerConfig(riot_id=riot_id, platform=platform, region=region))

    # Build settings
    general = GeneralSettings(**data.get("general", {}))
    scheduler = SchedulerSettings(**data.get("scheduler", {}))
    notifications = NotificationSettings(**data.get("notifications", {}))
    web_ui = WebUISettings(**data.get("web_ui", {}))

    return Settings(
        general=general,
        scheduler=scheduler,
        notifications=notifications,
        web_ui=web_ui,
        players=players,
    )


def save_config(settings: Settings, config_path: str = "config.toml") -> None:
    """Save settings to config.toml"""
    path = Path(config_path)

    # Convert to dict for TOML serialization
    data = {
        "general": settings.general.model_dump(),
        "scheduler": settings.scheduler.model_dump(),
        "notifications": settings.notifications.model_dump(),
        "web_ui": settings.web_ui.model_dump(),
        "players": [
            {
                "riot_id": str(p.riot_id),
                "platform": p.platform.value,
                "region": p.region.value if p.region else None,
            }
            for p in settings.players
        ],
    }

    # Remove None values
    def clean_dict(d: dict) -> dict:
        return {k: v for k, v in d.items() if v is not None}

    data = clean_dict(data)
    data["players"] = [clean_dict(p) for p in data["players"]]

    with open(path, "wb") as f:
        tomli_w.dump(data, f)


def load_env() -> EnvSettings:
    """Load environment variables from .env file"""
    return EnvSettings()


# Global config instance (loaded once)
_config: Optional[Settings] = None
_env: Optional[EnvSettings] = None


def get_config() -> Settings:
    """Get global config instance (loads on first call)"""
    global _config
    if _config is None:
        _config = load_config()
    return _config


def get_env() -> EnvSettings:
    """Get global env settings instance (loads on first call)"""
    global _env
    if _env is None:
        _env = load_env()
    return _env


def reload_config(config_path: Optional[str] = None) -> Settings:
    """Force reload configuration from file"""
    global _config
    _config = load_config(config_path)
    return _config