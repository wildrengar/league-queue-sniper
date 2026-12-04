# LoL Game End Notifier

A local Python application that notifies you the moment a League of Legends player finishes a match. Uses only the official Riot Games API with your Personal API Key.

## Features

- **Real-time detection**: Monitors players via Spectator-v5 API to detect `IN_GAME` → `IDLE` transitions
- **Multi-platform desktop notifications** with optional sound
- **Discord webhook support** (optional)
- **Local web UI** (FastAPI on 127.0.0.1) for player management and status viewing
- **Adaptive scheduler** with token-bucket rate limiting respecting Riot's rate limits
- **SQLite persistence** for PUUID caching and event logging
- **Simulation mode** for testing without API calls

## Installation

```bash
# Clone or navigate to the project
cd lol-game-end-notifier

# Create virtual environment
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Copy configuration examples
cp .env.example .env
cp config.example.toml config.toml

# Edit .env with your Riot API Key
# Edit config.toml with your player list and preferences
```

## Getting a Riot API Key

1. Go to [Riot Developer Portal](https://developer.riotgames.com/)
2. Log in with your Riot account
3. Create a new application → "Personal API Key"
4. Copy the key and add it to `.env`:
   ```
   RIOT_API_KEY=RGAPI-xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
   ```

## Configuration

### `.env` (secrets)
```ini
RIOT_API_KEY=your-personal-api-key-here
DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...  # optional
```

### `config.toml` (settings)
```toml
[general]
default_platform = "la2"           # Default platform for players (la2, la1, na1, euw1, br1, etc.)
max_players = 20                   # Maximum players to monitor
confirm_404 = true                 # Confirm 404 with second check (1-2s delay)
match_v5_enrichment = false        # Fetch gameEndTimestamp from Match-v5 after notification
log_level = "INFO"
log_file = "lolnotifier.log"

[scheduler]
idle_interval = 45                 # Seconds between checks for IDLE players
in_game_interval = 8               # Seconds between checks for IN_GAME players
early_game_interval = 20           # Interval for games < 12 minutes
early_game_threshold = 720         # Seconds (12 min) before switching to fast interval
safety_margin = 0.1                # 10% safety margin on rate limits

[notifications]
desktop_enabled = true
sound_enabled = false
sound_file = ""                    # Optional path to .wav/.mp3 file
discord_enabled = false            # Set true if DISCORD_WEBHOOK_URL is in .env

[web_ui]
enabled = true
host = "127.0.0.1"
port = 8080
```

## Usage

### CLI Mode (default)
```bash
# Run normally
python -m lolnotifier

# Run with simulation (no API calls)
python -m lolnotifier --simulate

# Run without web UI
python -m lolnotifier --no-web-ui

# Show help
python -m lolnotifier --help
```

### Web UI
When enabled, open http://127.0.0.1:8080 in your browser to:
- View real-time status of all players
- Add/remove players
- See recent game end events
- Monitor rate limit usage

### Simulation Mode
```bash
python -m lolnotifier --simulate
```
Simulates players entering/leaving games every few seconds to test notifications and scheduler logic without using the real API.

## Known Limitations

1. **Spectator API doesn't cover custom games** - Only detects matchmade games (ranked, normal, ARAM, etc.)
2. **Riot API latency** - There's an inherent delay of a few seconds between actual game end and API reflection
3. **`confirm_404` tradeoff** - When enabled (default), adds 1-2s delay to confirm game end, preventing false positives from transient 404s. When disabled, faster detection but risk of false notifications.
4. **Rate limits** - Personal keys limited to 20 req/s and 100 req/2min per region. The scheduler adapts intervals if player count exceeds budget.
5. **Platform vs Region** - Account-v1 uses regional clusters (americas, europe, asia, sea); Spectator-v5 uses platform (la2, na1, euw1, etc.). The app handles this mapping automatically.

## How the Request Budget Works

The scheduler calculates required requests per second based on:
- `IDLE` players × (1 / idle_interval)
- `IN_GAME` players × (1 / in_game_interval) — or early_game_interval if game < 12 min

If total demand exceeds the rate limit (with safety margin), intervals are scaled up proportionally, prioritizing IN_GAME players. A warning is shown in the console/UI when degrading precision.

## Project Structure

```
lol-game-end-notifier/
├── README.md
├── requirements.txt
├── .env.example
├── .gitignore
├── config.example.toml
├── src/lolnotifier/
│   ├── __init__.py
│   ├── main.py              # CLI entrypoint
│   ├── config.py            # Configuration loading
│   ├── constants.py         # API endpoints, platform→region mapping
│   ├── riot_api.py          # HTTP client for Riot APIs
│   ├── rate_limiter.py      # Token bucket rate limiter (dual window)
│   ├── scheduler.py         # Adaptive scheduler
│   ├── state_machine.py     # Player state machine (UNKNOWN/IDLE/IN_GAME)
│   ├── storage.py           # SQLite persistence
│   ├── models.py            # Pydantic/dataclass models
│   ├── notifiers/
│   │   ├── base.py          # Abstract notifier interface
│   │   ├── desktop.py       # Desktop notifications (plyer)
│   │   └── discord.py       # Discord webhook notifier
│   └── web/                 # FastAPI web UI
│       ├── __init__.py
│       ├── app.py
│       ├── routes.py
│       └── templates/
└── tests/
    ├── __init__.py
    ├── test_state_machine.py
    ├── test_rate_limiter.py
    ├── test_scheduler.py
    ├── test_riot_api.py
    └── test_models.py
```

## Testing

```bash
# Run all tests
pytest

# Run with coverage
pytest --cov=lolnotifier

# Run specific test file
pytest tests/test_state_machine.py -v
```

## License

MIT