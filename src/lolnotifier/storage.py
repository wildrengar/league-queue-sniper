"""
SQLite persistence for PUUID cache and game end events.
Uses aiosqlite for async operations.
"""

import aiosqlite
import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional, List, Dict, Any

from lolnotifier.models import PlayerStateInfo, GameEndEvent, PlayerConfig
from lolnotifier.constants import PlayerState, Platform, RegionalCluster

logger = logging.getLogger(__name__)

SCHEMA = """
-- PUUID cache: maps Riot ID + platform to PUUID
CREATE TABLE IF NOT EXISTS puuid_cache (
    game_name TEXT NOT NULL,
    tag_line TEXT NOT NULL,
    platform TEXT NOT NULL,
    puuid TEXT NOT NULL,
    resolved_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (game_name, tag_line, platform)
);

-- Player runtime state
CREATE TABLE IF NOT EXISTS player_state (
    player_id TEXT PRIMARY KEY,  -- gameName#tagLine
    game_name TEXT NOT NULL,
    tag_line TEXT NOT NULL,
    platform TEXT NOT NULL,
    region TEXT NOT NULL,
    puuid TEXT,
    state TEXT NOT NULL DEFAULT 'UNKNOWN',
    game_id INTEGER,
    game_start_time INTEGER,
    game_length INTEGER,
    last_checked TIMESTAMP,
    last_state_change TIMESTAMP,
    error_count INTEGER DEFAULT 0,
    last_error TEXT,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Game end events log
CREATE TABLE IF NOT EXISTS game_end_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    player_id TEXT NOT NULL,
    game_name TEXT NOT NULL,
    tag_line TEXT NOT NULL,
    platform TEXT NOT NULL,
    detected_at TIMESTAMP NOT NULL,
    game_id INTEGER NOT NULL,
    game_start_time INTEGER NOT NULL,
    game_length INTEGER NOT NULL,
    game_end_timestamp INTEGER,
    detection_delay_seconds REAL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Index for faster queries
CREATE INDEX IF NOT EXISTS idx_game_end_events_player ON game_end_events(player_id);
CREATE INDEX IF NOT EXISTS idx_game_end_events_detected ON game_end_events(detected_at);
CREATE INDEX IF NOT EXISTS idx_player_state_puuid ON player_state(puuid);
"""


class Storage:
    """Async SQLite storage for the application."""

    def __init__(self, db_path: str = "lolnotifier.db"):
        self.db_path = Path(db_path)
        self._db: Optional[aiosqlite.Connection] = None

    async def connect(self) -> None:
        """Initialize database connection and create tables."""
        self._db = await aiosqlite.connect(self.db_path)
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(SCHEMA)
        await self._db.commit()
        logger.info(f"Database connected: {self.db_path}")

    async def close(self) -> None:
        """Close database connection."""
        if self._db:
            await self._db.close()
            self._db = None
            logger.info("Database closed")

    @asynccontextmanager
    async def transaction(self):
        """Context manager for database transactions."""
        if not self._db:
            raise RuntimeError("Database not connected")
        async with self._db.transaction():
            yield self._db

    # ============================================================
    # PUUID Cache
    # ============================================================

    async def get_puuid(self, game_name: str, tag_line: str, platform: Platform) -> Optional[str]:
        """Get cached PUUID for a player."""
        async with self._db.execute(
            "SELECT puuid FROM puuid_cache WHERE game_name = ? AND tag_line = ? AND platform = ?",
            (game_name, tag_line, platform.value)
        ) as cursor:
            row = await cursor.fetchone()
            return row["puuid"] if row else None

    async def set_puuid(self, game_name: str, tag_line: str, platform: Platform, puuid: str) -> None:
        """Cache PUUID for a player."""
        await self._db.execute(
            """INSERT OR REPLACE INTO puuid_cache (game_name, tag_line, platform, puuid, resolved_at)
               VALUES (?, ?, ?, ?, ?)""",
            (game_name, tag_line, platform.value, puuid, datetime.utcnow().isoformat())
        )
        await self._db.commit()

    # ============================================================
    # Player State
    # ============================================================

    async def save_player_state(self, state: PlayerStateInfo) -> None:
        """Save or update player runtime state."""
        await self._db.execute(
            """INSERT OR REPLACE INTO player_state
               (player_id, game_name, tag_line, platform, region, puuid, state,
                game_id, game_start_time, game_length, last_checked, last_state_change,
                error_count, last_error, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                state.player_id,
                state.riot_id.game_name,
                state.riot_id.tag_line,
                state.platform.value,
                state.region.value,
                state.puuid,
                state.state.value,
                state.game_id,
                state.game_start_time,
                state.game_length,
                state.last_checked.isoformat() if state.last_checked else None,
                state.last_state_change.isoformat() if state.last_state_change else None,
                state.error_count,
                state.last_error,
                datetime.utcnow().isoformat(),
            )
        )
        await self._db.commit()

    async def load_player_state(self, player_id: str) -> Optional[PlayerStateInfo]:
        """Load player runtime state from database."""
        async with self._db.execute(
            "SELECT * FROM player_state WHERE player_id = ?",
            (player_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None

            return PlayerStateInfo(
                player_id=row["player_id"],
                riot_id=type('RiotId', (), {'game_name': row["game_name"], 'tag_line': row["tag_line"]})(),
                platform=Platform(row["platform"]),
                region=RegionalCluster(row["region"]),
                puuid=row["puuid"],
                state=PlayerState(row["state"]),
                game_id=row["game_id"],
                game_start_time=row["game_start_time"],
                game_length=row["game_length"],
                last_checked=datetime.fromisoformat(row["last_checked"]) if row["last_checked"] else None,
                last_state_change=datetime.fromisoformat(row["last_state_change"]) if row["last_state_change"] else None,
                error_count=row["error_count"],
                last_error=row["last_error"],
            )

    async def load_all_player_states(self) -> List[PlayerStateInfo]:
        """Load all player states from database."""
        async with self._db.execute("SELECT * FROM player_state") as cursor:
            rows = await cursor.fetchall()
            return [
                PlayerStateInfo(
                    player_id=row["player_id"],
                    riot_id=type('RiotId', (), {'game_name': row["game_name"], 'tag_line': row["tag_line"]})(),
                    platform=Platform(row["platform"]),
                    region=RegionalCluster(row["region"]),
                    puuid=row["puuid"],
                    state=PlayerState(row["state"]),
                    game_id=row["game_id"],
                    game_start_time=row["game_start_time"],
                    game_length=row["game_length"],
                    last_checked=datetime.fromisoformat(row["last_checked"]) if row["last_checked"] else None,
                    last_state_change=datetime.fromisoformat(row["last_state_change"]) if row["last_state_change"] else None,
                    error_count=row["error_count"],
                    last_error=row["last_error"],
                )
                for row in rows
            ]

    async def delete_player_state(self, player_id: str) -> None:
        """Delete player state from database."""
        await self._db.execute("DELETE FROM player_state WHERE player_id = ?", (player_id,))
        await self._db.commit()

    # ============================================================
    # Game End Events
    # ============================================================

    async def save_game_end_event(self, event: GameEndEvent) -> int:
        """Save a game end event and return its ID."""
        cursor = await self._db.execute(
            """INSERT INTO game_end_events
               (player_id, game_name, tag_line, platform, detected_at, game_id,
                game_start_time, game_length, game_end_timestamp, detection_delay_seconds)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                event.player_id,
                event.riot_id.game_name,
                event.riot_id.tag_line,
                event.platform.value,
                event.detected_at.isoformat(),
                event.game_id,
                event.game_start_time,
                event.game_length,
                event.game_end_timestamp,
                event.detection_delay_seconds,
            )
        )
        await self._db.commit()
        return cursor.lastrowid

    async def get_recent_events(self, limit: int = 50, player_id: Optional[str] = None) -> List[GameEndEvent]:
        """Get recent game end events."""
        query = "SELECT * FROM game_end_events"
        params: List[Any] = []

        if player_id:
            query += " WHERE player_id = ?"
            params.append(player_id)

        query += " ORDER BY detected_at DESC LIMIT ?"
        params.append(limit)

        async with self._db.execute(query, params) as cursor:
            rows = await cursor.fetchall()
            return [
                GameEndEvent(
                    player_id=row["player_id"],
                    riot_id=type('RiotId', (), {'game_name': row["game_name"], 'tag_line': row["tag_line"]})(),
                    platform=Platform(row["platform"]),
                    detected_at=datetime.fromisoformat(row["detected_at"]),
                    game_id=row["game_id"],
                    game_start_time=row["game_start_time"],
                    game_length=row["game_length"],
                    game_end_timestamp=row["game_end_timestamp"],
                    detection_delay_seconds=row["detection_delay_seconds"],
                )
                for row in rows
            ]

    async def get_event_count(self, player_id: Optional[str] = None) -> int:
        """Get total count of game end events."""
        query = "SELECT COUNT(*) as count FROM game_end_events"
        params: List[Any] = []
        if player_id:
            query += " WHERE player_id = ?"
            params.append(player_id)

        async with self._db.execute(query, params) as cursor:
            row = await cursor.fetchone()
            return row["count"] if row else 0


# Global storage instance
_storage: Optional[Storage] = None


async def get_storage(db_path: str = "lolnotifier.db") -> Storage:
    """Get or create global storage instance."""
    global _storage
    if _storage is None:
        _storage = Storage(db_path)
        await _storage.connect()
    return _storage


async def close_storage() -> None:
    """Close global storage instance."""
    global _storage
    if _storage:
        await _storage.close()
        _storage = None