"""
Discord webhook notifier for game end events.
"""

import asyncio
import logging
from datetime import datetime
from typing import Optional

import httpx

from lolnotifier.models import GameEndEvent
from lolnotifier.notifiers.base import BaseNotifier

logger = logging.getLogger(__name__)


class DiscordNotifier(BaseNotifier):
    """Send game end notifications to Discord via webhook."""

    def __init__(
        self,
        webhook_url: str,
        enabled: bool = True,
        username: str = "LoL Game End Notifier",
        avatar_url: str = "",
    ):
        self._webhook_url = webhook_url
        self._enabled = enabled and bool(webhook_url)
        self._username = username
        self._avatar_url = avatar_url
        self._client: Optional[httpx.AsyncClient] = None

    @property
    def name(self) -> str:
        return "Discord"

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=10.0)
        return self._client

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    def _build_embed(self, event: GameEndEvent) -> dict:
        """Build Discord embed for game end event."""
        player_name = str(event.riot_id)
        detected_time = event.detected_at.strftime("%Y-%m-%d %H:%M:%S UTC")

        # Determine color based on delay (green = fast, yellow = medium, red = slow)
        color = 0x00FF00  # Green
        if event.detection_delay_seconds is not None:
            if event.detection_delay_seconds > 30:
                color = 0xFF0000  # Red
            elif event.detection_delay_seconds > 10:
                color = 0xFFAA00  # Yellow

        embed = {
            "title": f"🎮 Game Ended: {player_name}",
            "color": color,
            "timestamp": event.detected_at.isoformat() + "Z",
            "fields": [
                {
                    "name": "Detected At",
                    "value": detected_time,
                    "inline": True,
                },
                {
                    "name": "Game ID",
                    "value": str(event.game_id),
                    "inline": True,
                },
                {
                    "name": "Game Duration",
                    "value": self._format_duration(event.game_length),
                    "inline": True,
                },
            ],
            "footer": {
                "text": "LoL Game End Notifier"
            }
        }

        if event.detection_delay_seconds is not None:
            embed["fields"].append({
                "name": "Detection Delay",
                "value": f"{event.detection_delay_seconds:.1f}s",
                "inline": True,
            })

        if event.game_end_timestamp:
            actual_end = datetime.fromtimestamp(event.game_end_timestamp / 1000).strftime("%H:%M:%S UTC")
            embed["fields"].append({
                "name": "Actual Game End",
                "value": actual_end,
                "inline": True,
            })

        return embed

    def _format_duration(self, seconds: int) -> str:
        """Format seconds as MM:SS or HH:MM:SS."""
        if seconds < 3600:
            return f"{seconds // 60}:{seconds % 60:02d}"
        hours = seconds // 3600
        minutes = (seconds % 3600) // 60
        secs = seconds % 60
        return f"{hours}:{minutes:02d}:{secs:02d}"

    async def notify(self, event: GameEndEvent) -> bool:
        """Send notification to Discord webhook."""
        if not self.enabled:
            return False

        try:
            client = await self._get_client()

            payload = {
                "username": self._username,
                "embeds": [self._build_embed(event)],
            }

            if self._avatar_url:
                payload["avatar_url"] = self._avatar_url

            response = await client.post(self._webhook_url, json=payload)
            response.raise_for_status()

            logger.info(f"Discord notification sent for {event.riot_id}")
            return True

        except httpx.HTTPStatusError as e:
            logger.error(f"Discord webhook error: {e.response.status_code} - {e.response.text}")
            return False
        except Exception as e:
            logger.error(f"Failed to send Discord notification: {e}")
            return False

    async def test(self) -> bool:
        """Test Discord webhook."""
        if not self.enabled:
            return False

        try:
            client = await self._get_client()

            payload = {
                "username": self._username,
                "content": "✅ LoL Game End Notifier - Discord webhook test successful!",
            }

            if self._avatar_url:
                payload["avatar_url"] = self._avatar_url

            response = await client.post(self._webhook_url, json=payload)
            response.raise_for_status()

            logger.info("Discord webhook test successful")
            return True

        except Exception as e:
            logger.error(f"Discord webhook test failed: {e}")
            return False