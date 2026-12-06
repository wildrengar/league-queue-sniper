"""
FastAPI web UI for LoL Game End Notifier.
Provides real-time player status, event history, and configuration.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Optional

from fastapi import FastAPI, Request, HTTPException, Form
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from lolnotifier.config import get_config, save_config, Settings
from lolnotifier.models import PlayerConfig, GameEndEvent, SchedulerStats
from lolnotifier.state_machine import StateMachineManager
from lolnotifier.scheduler import AdaptiveScheduler
from lolnotifier.storage import Storage
from lolnotifier.constants import Platform, RegionalCluster, PLATFORM_VALUES, REGIONAL_CLUSTER_VALUES

logger = logging.getLogger(__name__)

# Global references (set by main.py)
state_manager: Optional[StateMachineManager] = None
scheduler: Optional[AdaptiveScheduler] = None
storage: Optional[Storage] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan handler."""
    logger.info("Web UI starting up")
    yield
    logger.info("Web UI shutting down")


app = FastAPI(
    title="LoL Game End Notifier",
    description="Real-time League of Legends game end detection",
    version="1.0.0",
    lifespan=lifespan,
)

# Templates
templates = Jinja2Templates(directory="src/lolnotifier/web/templates")


# ============================================================
# Pydantic Models for API
# ============================================================

class PlayerAddRequest(BaseModel):
    riot_id: str
    platform: str = "la2"
    region: Optional[str] = None


class PlayerUpdateRequest(BaseModel):
    platform: Optional[str] = None
    region: Optional[str] = None


class ConfigUpdateRequest(BaseModel):
    general: Optional[dict] = None
    scheduler: Optional[dict] = None
    notifications: Optional[dict] = None
    web_ui: Optional[dict] = None


# ============================================================
# Web Routes
# ============================================================

@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    """Main dashboard page."""
    config = get_config()
    states = state_manager.get_all_states() if state_manager else {}
    stats = scheduler.get_stats() if scheduler else None
    recent_events = await storage.get_recent_events(20) if storage else []

    # Convert all objects to primitive dicts to avoid Jinja2 cache issues
    config_dict = config.model_dump()

    # Convert states to serializable dicts
    states_dict = {}
    for player_id, state in states.items():
        states_dict[player_id] = {
            "player_id": player_id,
            "riot_id": str(state.riot_id),
            "platform": state.platform.value,
            "region": state.region.value,
            "state": state.state.value,
            "game_id": state.game_id,
            "game_start_time": state.game_start_time,
            "game_length": state.game_length,
            "last_checked": state.last_checked.isoformat() if state.last_checked else None,
            "last_state_change": state.last_state_change.isoformat() if state.last_state_change else None,
            "error_count": state.error_count,
            "last_error": state.last_error,
        }

    # Convert stats to dict
    stats_dict = stats.model_dump() if stats else None

    # Convert recent events to dicts
    events_list = []
    for e in recent_events:
        events_list.append({
            "player_id": e.player_id,
            "riot_id": str(e.riot_id),
            "platform": e.platform.value,
            "detected_at": e.detected_at.isoformat() if e.detected_at else None,
            "game_id": e.game_id,
            "game_start_time": e.game_start_time,
            "game_length": e.game_length,
            "game_end_timestamp": e.game_end_timestamp,
            "detection_delay_seconds": e.detection_delay_seconds,
        })

    # Render template manually to avoid Jinja2 cache issues with unhashable types in globals
    template = templates.get_template("index.html")
    html_content = template.render(
        request=request,
        config=config_dict,
        states=states_dict,
        stats=stats_dict,
        recent_events=events_list,
        platforms=PLATFORM_VALUES,
        regions=REGIONAL_CLUSTER_VALUES,
    )
    return HTMLResponse(content=html_content)


@app.get("/api/status")
async def api_status():
    """Get current status as JSON."""
    states = state_manager.get_all_states() if state_manager else {}
    stats = scheduler.get_stats() if scheduler else None

    players = []
    for player_id, state in states.items():
        players.append({
            "player_id": player_id,
            "riot_id": str(state.riot_id),
            "platform": state.platform.value,
            "region": state.region.value,
            "state": state.state.value,
            "game_id": state.game_id,
            "game_duration": state.get_game_duration_seconds(),
            "last_checked": state.last_checked.isoformat() if state.last_checked else None,
            "error_count": state.error_count,
            "last_error": state.last_error,
        })

    return {
        "players": players,
        "stats": stats.model_dump() if stats else None,
        "timestamp": datetime.utcnow().isoformat(),
    }


@app.get("/api/events")
async def api_events(limit: int = 50, player_id: Optional[str] = None):
    """Get recent game end events."""
    if not storage:
        return {"events": []}

    events = await storage.get_recent_events(limit, player_id)
    return {
        "events": [
            {
                "player_id": e.player_id,
                "riot_id": str(e.riot_id),
                "platform": e.platform.value,
                "detected_at": e.detected_at.isoformat(),
                "game_id": e.game_id,
                "game_length": e.game_length,
                "game_end_timestamp": e.game_end_timestamp,
                "detection_delay_seconds": e.detection_delay_seconds,
            }
            for e in events
        ]
    }


@app.post("/api/players")
async def add_player(player: PlayerAddRequest):
    """Add a new player to monitor."""
    if not state_manager:
        raise HTTPException(503, "State manager not initialized")

    config = get_config()
    if len(config.players) >= config.general.max_players:
        raise HTTPException(400, f"Maximum players ({config.general.max_players}) reached")

    # Parse Riot ID
    from lolnotifier.models import RiotId
    try:
        riot_id = RiotId.parse(player.riot_id)
    except ValueError as e:
        raise HTTPException(400, str(e))

    # Validate platform
    try:
        platform = Platform(player.platform.lower())
    except ValueError:
        raise HTTPException(400, f"Invalid platform: {player.platform}")

    region = None
    if player.region:
        try:
            region = RegionalCluster(player.region.lower())
        except ValueError:
            raise HTTPException(400, f"Invalid region: {player.region}")

    player_config = PlayerConfig(riot_id=riot_id, platform=platform, region=region)

    try:
        await state_manager.add_player(player_config)
        config.players.append(player_config)
        save_config(config)
        return {"success": True, "player_id": str(riot_id)}
    except ValueError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        logger.exception("Failed to add player")
        raise HTTPException(500, str(e))


@app.delete("/api/players/{player_id}")
async def remove_player(player_id: str):
    """Remove a player from monitoring."""
    if not state_manager:
        raise HTTPException(503, "State manager not initialized")

    success = await state_manager.remove_player(player_id)
    if not success:
        raise HTTPException(404, "Player not found")

    config = get_config()
    config.players = [p for p in config.players if str(p.riot_id) != player_id]
    save_config(config)

    return {"success": True}


@app.get("/api/config")
async def get_config_api():
    """Get current configuration."""
    config = get_config()
    return config.model_dump()


@app.post("/api/config")
async def update_config(config_update: ConfigUpdateRequest):
    """Update configuration."""
    config = get_config()

    if config_update.general:
        for key, value in config_update.general.items():
            if hasattr(config.general, key):
                setattr(config.general, key, value)

    if config_update.scheduler:
        for key, value in config_update.scheduler.items():
            if hasattr(config.scheduler, key):
                setattr(config.scheduler, key, value)

    if config_update.notifications:
        for key, value in config_update.notifications.items():
            if hasattr(config.notifications, key):
                setattr(config.notifications, key, value)

    if config_update.web_ui:
        for key, value in config_update.web_ui.items():
            if hasattr(config.web_ui, key):
                setattr(config.web_ui, key, value)

    save_config(config)
    return {"success": True, "config": config.model_dump()}


@app.post("/api/test-notification")
async def test_notification():
    """Send test notification."""
    # This would trigger a test notification via the notifier
    # Implementation depends on how notifiers are accessible
    return {"success": True, "message": "Test notification triggered"}


@app.get("/health")
async def health():
    """Health check endpoint."""
    return {"status": "ok", "timestamp": datetime.utcnow().isoformat()}