"""
Pytest configuration and fixtures.
"""

import pytest
import asyncio
from unittest.mock import AsyncMock, MagicMock

# Enable asyncio for pytest
pytest_plugins = ("pytest_asyncio",)


@pytest.fixture(scope="session")
def event_loop():
    """Create event loop for async tests."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture
def mock_riot_id():
    """Mock RiotId for testing."""
    from lolnotifier.models import RiotId
    return RiotId(game_name="TestPlayer", tag_line="TAG")


@pytest.fixture
def mock_player_config(mock_riot_id):
    """Mock PlayerConfig for testing."""
    from lolnotifier.models import PlayerConfig
    from lolnotifier.constants import Platform
    return PlayerConfig(riot_id=mock_riot_id, platform=Platform.LA2)