"""
Base notifier interface for extensibility.
"""

from abc import ABC, abstractmethod
from typing import Optional

from lolnotifier.models import GameEndEvent


class BaseNotifier(ABC):
    """Abstract base class for notifiers."""

    @abstractmethod
    async def notify(self, event: GameEndEvent) -> bool:
        """
        Send a notification for a game end event.
        Returns True if successful, False otherwise.
        """
        pass

    @abstractmethod
    async def test(self) -> bool:
        """Test if notifier is working. Returns True if OK."""
        pass

    @property
    @abstractmethod
    def name(self) -> str:
        """Notifier name for logging."""
        pass

    @property
    @abstractmethod
    def enabled(self) -> bool:
        """Whether notifier is enabled."""
        pass