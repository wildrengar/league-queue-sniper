"""
Desktop notifications using plyer (cross-platform).
Supports Windows, macOS, Linux.
"""

import asyncio
import logging
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

from lolnotifier.models import GameEndEvent
from lolnotifier.notifiers.base import BaseNotifier

logger = logging.getLogger(__name__)


class DesktopNotifier(BaseNotifier):
    """Desktop notifications via plyer with optional sound."""

    def __init__(
        self,
        enabled: bool = True,
        sound_enabled: bool = False,
        sound_file: str = "",
        app_name: str = "LoL Game End Notifier",
    ):
        self._enabled = enabled
        self._sound_enabled = sound_enabled
        self._sound_file = sound_file
        self._app_name = app_name
        self._notifier = None
        self._plyer_available = False
        self._init_notifier()

    def _init_notifier(self) -> None:
        """Initialize plyer notifier."""
        if not self._enabled:
            return

        try:
            from plyer import notification
            self._notifier = notification
            self._plyer_available = True
            logger.info("Desktop notifier initialized (plyer)")
        except ImportError:
            logger.warning("plyer not available, desktop notifications disabled")
            self._enabled = False
        except Exception as e:
            logger.warning(f"Failed to initialize desktop notifier: {e}")
            self._enabled = False

    @property
    def name(self) -> str:
        return "Desktop"

    @property
    def enabled(self) -> bool:
        return self._enabled and self._plyer_available

    async def notify(self, event: GameEndEvent) -> bool:
        """Send desktop notification."""
        if not self.enabled:
            return False

        try:
            # Format notification
            player_name = str(event.riot_id)
            detected_time = event.detected_at.strftime("%H:%M:%S")

            title = f"🎮 {player_name} - Game Ended"
            message = f"Detected at {detected_time} UTC"

            if event.detection_delay_seconds is not None:
                message += f" (delay: {event.detection_delay_seconds:.1f}s)"

            # Send notification in thread pool (plyer is sync)
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(
                None,
                lambda: self._notifier.notify(
                    title=title,
                    message=message,
                    app_name=self._app_name,
                    timeout=10,
                )
            )

            # Play sound if enabled
            if self._sound_enabled:
                await self._play_sound()

            logger.info(f"Desktop notification sent for {player_name}")
            return True

        except Exception as e:
            logger.error(f"Failed to send desktop notification: {e}")
            return False

    async def _play_sound(self) -> None:
        """Play notification sound."""
        try:
            if self._sound_file and Path(self._sound_file).exists():
                # Play custom sound file
                await self._play_sound_file(self._sound_file)
            else:
                # Play system default notification sound
                await self._play_system_sound()
        except Exception as e:
            logger.debug(f"Sound playback failed (non-critical): {e}")

    async def _play_sound_file(self, sound_file: str) -> None:
        """Play a sound file using platform-appropriate command."""
        loop = asyncio.get_event_loop()

        if sys.platform == "win32":
            # Windows: use PowerShell or winsound
            await loop.run_in_executor(
                None,
                lambda: subprocess.run(
                    ["powershell", "-c", f"(New-Object Media.SoundPlayer '{sound_file}').PlaySync()"],
                    capture_output=True,
                )
            )
        elif sys.platform == "darwin":
            # macOS: afplay
            await loop.run_in_executor(
                None,
                lambda: subprocess.run(["afplay", sound_file], capture_output=True)
            )
        else:
            # Linux: paplay, aplay, or play
            for cmd in [["paplay"], ["aplay"], ["play"]]:
                try:
                    await loop.run_in_executor(
                        None,
                        lambda: subprocess.run(cmd + [sound_file], capture_output=True)
                    )
                    return
                except FileNotFoundError:
                    continue
            logger.debug("No sound player found on Linux")

    async def _play_system_sound(self) -> None:
        """Play system default notification sound."""
        loop = asyncio.get_event_loop()

        if sys.platform == "win32":
            # Windows default notification sound
            import winsound
            await loop.run_in_executor(None, lambda: winsound.MessageBeep(winsound.MB_ICONASTERISK))
        elif sys.platform == "darwin":
            # macOS default sound
            await loop.run_in_executor(
                None,
                lambda: subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"], capture_output=True)
            )
        else:
            # Linux: try freedesktop sound theme
            for sound in ["/usr/share/sounds/freedesktop/stereo/message-new-instant.oga",
                          "/usr/share/sounds/ubuntu/stereo/message.ogg"]:
                if Path(sound).exists():
                    await self._play_sound_file(sound)
                    return

    async def test(self) -> bool:
        """Test desktop notification."""
        if not self.enabled:
            return False

        try:
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(
                None,
                lambda: self._notifier.notify(
                    title="LoL Notifier Test",
                    message="Desktop notifications are working!",
                    app_name=self._app_name,
                    timeout=5,
                )
            )
            return True
        except Exception as e:
            logger.error(f"Desktop notifier test failed: {e}")
            return False


# Fallback notifier using system commands directly (no plyer)
class SystemNotifier(BaseNotifier):
    """Fallback notifier using OS-specific commands directly."""

    def __init__(self, enabled: bool = True, sound_enabled: bool = False):
        self._enabled = enabled
        self._sound_enabled = sound_enabled

    @property
    def name(self) -> str:
        return "System"

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def notify(self, event: GameEndEvent) -> bool:
        if not self.enabled:
            return False

        try:
            player_name = str(event.riot_id)
            detected_time = event.detected_at.strftime("%H:%M:%S")
            title = f"🎮 {player_name} - Game Ended"
            message = f"Detected at {detected_time} UTC"

            loop = asyncio.get_event_loop()

            if sys.platform == "win32":
                # Windows: Use PowerShell with BurntToast or simple balloon
                ps_script = f'''
                [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
                $template = [Windows.UI.Notifications.ToastTemplateType]::ToastText02
                $xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent($template)
                $text = $xml.GetElementsByTagName("text")
                $text[0].AppendChild($xml.CreateTextNode("{title}")) | Out-Null
                $text[1].AppendChild($xml.CreateTextNode("{message}")) | Out-Null
                $toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
                [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("LoL Notifier").Show($toast)
                '''
                await loop.run_in_executor(
                    None,
                    lambda: subprocess.run(["powershell", "-Command", ps_script], capture_output=True)
                )
            elif sys.platform == "darwin":
                # macOS: osascript
                script = f'display notification "{message}" with title "{title}"'
                await loop.run_in_executor(
                    None,
                    lambda: subprocess.run(["osascript", "-e", script], capture_output=True)
                )
            else:
                # Linux: notify-send
                await loop.run_in_executor(
                    None,
                    lambda: subprocess.run(["notify-send", title, message], capture_output=True)
                )

            if self._sound_enabled:
                await self._play_system_sound()

            return True

        except Exception as e:
            logger.error(f"System notification failed: {e}")
            return False

    async def _play_system_sound(self) -> None:
        """Play system sound."""
        loop = asyncio.get_event_loop()

        if sys.platform == "win32":
            import winsound
            await loop.run_in_executor(None, lambda: winsound.MessageBeep(winsound.MB_ICONASTERISK))
        elif sys.platform == "darwin":
            await loop.run_in_executor(
                None,
                lambda: subprocess.run(["afplay", "/System/Library/Sounds/Glass.aiff"], capture_output=True)
            )
        else:
            for sound in ["/usr/share/sounds/freedesktop/stereo/message-new-instant.oga",
                          "/usr/share/sounds/ubuntu/stereo/message.ogg"]:
                if Path(sound).exists():
                    await loop.run_in_executor(
                        None,
                        lambda: subprocess.run(["paplay", sound], capture_output=True)
                    )
                    return

    async def test(self) -> bool:
        return await self.notify(GameEndEvent(
            player_id="test",
            riot_id=type('RiotId', (), {'game_name': 'Test', 'tag_line': 'TEST'})(),
            platform=type('Platform', (), {'value': 'la2'})(),
            detected_at=datetime.utcnow(),
            game_id=0,
            game_start_time=0,
            game_length=0,
        ))