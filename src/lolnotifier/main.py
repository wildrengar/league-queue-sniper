"""
Main entry point for LoL Game End Notifier.
"""

import asyncio
import logging
import signal
import sys
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Optional

import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.panel import Panel
from rich.table import Table

from lolnotifier.config import load_config, load_env, get_config, reload_config, Settings
from lolnotifier.storage import get_storage, close_storage
from lolnotifier.riot_api import get_api_client, close_api_client, RiotApiClient
from lolnotifier.rate_limiter import RateLimiter
from lolnotifier.state_machine import StateMachineManager, StateTransition
from lolnotifier.scheduler import AdaptiveScheduler
from lolnotifier.notifiers import DesktopNotifier, SystemNotifier, DiscordNotifier
from lolnotifier.models import GameEndEvent, PlayerConfig, RiotId
from lolnotifier.constants import PlayerState, Platform

# Rich console for pretty output
console = Console()

# Global references
state_manager: Optional[StateMachineManager] = None
scheduler: Optional[AdaptiveScheduler] = None
api_client: Optional[RiotApiClient] = None
storage = None
notifiers = []

app = typer.Typer(
    name="lolnotifier",
    help="LoL Game End Notifier - Detect when players finish matches",
    add_completion=False,
)


def setup_logging(level: str = "INFO", log_file: str = "") -> None:
    """Configure logging with rich handler and optional file output."""
    log_level = getattr(logging, level.upper(), logging.INFO)

    handlers = [RichHandler(console=console, rich_tracebacks=True, markup=True)]
    if log_file:
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(logging.Formatter(
            "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
        ))
        handlers.append(file_handler)

    logging.basicConfig(
        level=log_level,
        format="%(message)s",
        datefmt="[%X]",
        handlers=handlers,
    )

    # Reduce noise from libraries
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


async def setup_notifiers(config: Settings) -> list:
    """Initialize notifiers based on configuration."""
    notifiers = []

    # Desktop notifier
    if config.notifications.desktop_enabled:
        try:
            notifier = DesktopNotifier(
                enabled=True,
                sound_enabled=config.notifications.sound_enabled,
                sound_file=config.notifications.sound_file,
            )
            if notifier.enabled:
                notifiers.append(notifier)
                console.print("[green]✓[/green] Desktop notifier enabled")
            else:
                # Fallback to system notifier
                notifier = SystemNotifier(
                    enabled=True,
                    sound_enabled=config.notifications.sound_enabled,
                )
                if notifier.enabled:
                    notifiers.append(notifier)
                    console.print("[green]✓[/green] System notifier enabled (fallback)")
        except Exception as e:
            console.print(f"[yellow]⚠[/yellow] Desktop notifier failed: {e}")

    # Discord notifier
    if config.notifications.discord_enabled:
        env = load_env()
        if env.discord_webhook_url:
            notifier = DiscordNotifier(
                webhook_url=env.discord_webhook_url,
                enabled=True,
            )
            if await notifier.test():
                notifiers.append(notifier)
                console.print("[green]✓[/green] Discord notifier enabled")
            else:
                console.print("[red]✗[/red] Discord webhook test failed")
                await notifier.close()
        else:
            console.print("[yellow]⚠[/yellow] Discord enabled but no webhook URL in .env")

    return notifiers


async def notify_game_end(event: GameEndEvent) -> None:
    """Send game end notification via all enabled notifiers."""
    player_name = str(event.riot_id)
    detected = event.detected_at.strftime("%H:%M:%S")

    # Console output
    delay_str = f" (delay: {event.detection_delay_seconds:.1f}s)" if event.detection_delay_seconds else ""
    console.print(Panel(
        f"[bold cyan]{player_name}[/bold cyan] finished a game\n"
        f"Detected at: [yellow]{detected} UTC[/yellow]{delay_str}\n"
        f"Game ID: [dim]{event.game_id}[/dim] | Duration: {event.game_length // 60}:{event.game_length % 60:02d}",
        title="🎮 Game Ended",
        border_style="green",
    ))

    # Send to all notifiers
    for notifier in notifiers:
        try:
            await notifier.notify(event)
        except Exception as e:
            logging.getLogger(__name__).error(f"Notifier {notifier.name} failed: {e}")


async def run_simulation(
    config: Settings,
    state_mgr: StateMachineManager,
    sched: AdaptiveScheduler,
    duration: int = 60,
) -> None:
    """Run simulation mode for testing."""
    console.print(Panel(
        "[bold]Simulation Mode[/bold]\n"
        "Simulating players entering/leaving games every few seconds.\n"
        "No real API calls are made.",
        title="🧪 Simulation",
        border_style="blue",
    ))

    import random
    from lolnotifier.models import SpectatorGameInfo

    # Create mock players if none configured
    if not config.players:
        mock_players = [
            PlayerConfig(riot_id=RiotId.parse(f"TestPlayer{i}#TEST"), platform=Platform.LA2)
            for i in range(1, 4)
        ]
        config.players = mock_players

    for player_config in config.players:
        await state_mgr.add_player(player_config)
        state = state_mgr.get_player_state(str(player_config.riot_id))
        sched.add_player(str(player_config.riot_id), state)

    sched.start()

    start_time = asyncio.get_event_loop().time()
    # Initialize all players to "idle" state
    simulation_state = {
        str(player_config.riot_id): "idle" for player_config in config.players
    }

    async def simulate():
        while asyncio.get_event_loop().time() - start_time < duration:
            for player_id in list(simulation_state.keys()):
                state = simulation_state[player_id]

                if state == "idle" and random.random() < 0.3:
                    # Start game
                    simulation_state[player_id] = "in_game"
                    game_info = SpectatorGameInfo(
                        gameId=random.randint(1000000000, 9999999999),
                        gameType="MATCHED_GAME",
                        gameStartTime=int(datetime.utcnow().timestamp() * 1000) - random.randint(0, 600000),
                        mapId=11,
                        gameLength=random.randint(600, 2400),
                        platformId="LA2",
                        gameMode="CLASSIC",
                        gameQueueConfigId=420,
                        participants=[{"puuid": "test-puuid"}],
                    )
                    # Manually trigger state transition
                    machine = state_mgr.machines.get(player_id)
                    if machine and machine._state:
                        machine._state.game_id = game_info.game_id
                        machine._state.game_start_time = game_info.game_start_time
                        machine._state.game_length = game_info.game_length
                        machine._state.state = PlayerState.IN_GAME
                        await state_mgr.storage.save_player_state(machine._state)
                        sched.update_player(player_id, machine._state)
                        console.print(f"[cyan]→ {player_id} entered game (simulated)[/cyan]")

                elif state == "in_game" and random.random() < 0.15:
                    # End game
                    simulation_state[player_id] = "idle"
                    machine = state_mgr.machines.get(player_id)
                    if machine and machine._state:
                        await machine._confirm_game_end()
                        sched.update_player(player_id, machine._state)

            await asyncio.sleep(2)

    await simulate()
    sched.stop()
    console.print("[green]Simulation complete[/green]")


async def initialize_app(config: Settings, simulate: bool = False) -> tuple:
    """Initialize all application components."""
    global state_manager, scheduler, api_client, storage, notifiers

    # Initialize storage
    storage = await get_storage()

    # Initialize API client (skip in simulation mode)
    if not simulate:
        api_client = await get_api_client()
    else:
        # Create a mock API client for simulation
        api_client = None

    # Initialize rate limiter
    rate_limiter = RateLimiter(
        app_limit_per_sec=20,
        app_limit_per_2min=100,
        safety_margin=config.scheduler.safety_margin,
    )

    # Initialize state manager (with mock API client for simulation)
    if simulate:
        from unittest.mock import AsyncMock
        from lolnotifier.riot_api import RiotApiClient
        from lolnotifier.models import AccountDto
        mock_api_client = AsyncMock(spec=RiotApiClient)
        mock_api_client.get_active_game = AsyncMock(return_value=None)
        # Mock PUUID resolution for all players
        mock_api_client.get_account_by_riot_id = AsyncMock(
            side_effect=lambda game_name, tag_line, region: AccountDto(
                puuid=f"mock-puuid-{game_name}",
                game_name=game_name,
                tag_line=tag_line,
            )
        )
        state_manager = StateMachineManager(
            api_client=mock_api_client,
            storage=storage,
            config=config,
        )
    else:
        state_manager = StateMachineManager(
            api_client=api_client,
            storage=storage,
            config=config,
        )
    state_manager.set_game_end_callback(notify_game_end)

    # Initialize scheduler
    async def check_callback(player_id: str):
        machine = state_manager.machines.get(player_id)
        if machine:
            return [await machine.check_state()]
        return []

    scheduler = AdaptiveScheduler(
        state_manager=state_manager,
        rate_limiter=rate_limiter,
        check_callback=check_callback,
    )

    # Initialize notifiers
    notifiers = await setup_notifiers(config)

    # Load configured players
    for player_config in config.players:
        try:
            await state_manager.add_player(player_config)
            state = state_manager.get_player_state(str(player_config.riot_id))
            if state:
                scheduler.add_player(str(player_config.riot_id), state)
        except ValueError as e:
            console.print(f"[red]✗[/red] Failed to add {player_config.riot_id}: {e}")
        except Exception as e:
            console.print(f"[red]✗[/red] Error adding {player_config.riot_id}: {e}")

    return state_manager, scheduler


async def run_monitoring(config: Settings) -> None:
    """Run the main monitoring loop."""
    state_mgr, sched = await initialize_app(config)

    if not state_mgr.machines:
        console.print("[yellow]⚠[/yellow] No players configured. Add players in config.toml or via web UI.")
        console.print("Web UI available at http://127.0.0.1:8080" if config.web_ui.enabled else "")

    sched.start()

    console.print(Panel(
        f"[bold]Monitoring started[/bold]\n"
        f"Players: {len(state_mgr.machines)}\n"
        f"Rate limit: 20 req/s, 100 req/2min (with {int(config.scheduler.safety_margin*100)}% margin)\n"
        f"Web UI: {'Enabled' if config.web_ui.enabled else 'Disabled'}",
        title="🟢 Running",
        border_style="green",
    ))

    # Keep running until interrupted
    try:
        while True:
            await asyncio.sleep(1)
    except asyncio.CancelledError:
        pass
    finally:
        sched.stop()
        console.print("[yellow]Stopping...[/yellow]")


async def run_web_ui(config: Settings) -> None:
    """Run the FastAPI web UI server."""
    import uvicorn
    from lolnotifier.web.app import app as web_app
    from lolnotifier.web.app import state_manager as web_state_manager
    from lolnotifier.web.app import scheduler as web_scheduler
    from lolnotifier.web.app import storage as web_storage

    # Set global references for web UI
    web_state_manager = state_manager
    web_scheduler = scheduler
    web_storage = storage

    config_obj = uvicorn.Config(
        web_app,
        host=config.web_ui.host,
        port=config.web_ui.port,
        log_level=config.general.log_level.lower(),
        access_log=False,
    )
    server = uvicorn.Server(config_obj)
    await server.serve()


async def shutdown() -> None:
    """Clean shutdown of all components."""
    global state_manager, scheduler, api_client, storage, notifiers

    if scheduler:
        await scheduler.stop()

    for notifier in notifiers:
        if hasattr(notifier, 'close'):
            await notifier.close()

    if api_client:
        await close_api_client()

    if storage:
        await close_storage()

    console.print("[green]Shutdown complete[/green]")


@app.command()
def main(
    simulate: bool = typer.Option(False, "--simulate", "-s", help="Run in simulation mode (no API calls)"),
    no_web_ui: bool = typer.Option(False, "--no-web-ui", help="Disable web UI"),
    config_file: str = typer.Option("config.toml", "--config", "-c", help="Path to config file"),
    log_level: str = typer.Option("INFO", "--log-level", "-l", help="Log level (DEBUG, INFO, WARNING, ERROR)"),
):
    """LoL Game End Notifier - Detect when players finish matches."""
    asyncio.run(_main_async(simulate, no_web_ui, config_file, log_level))


async def _main_async(
    simulate: bool,
    no_web_ui: bool,
    config_file: str,
    log_level: str,
) -> None:
    """Async implementation of main command."""
    # Load configuration
    config = load_config(config_file)
    config.general.log_level = log_level

    # Override web UI setting
    if no_web_ui:
        config.web_ui.enabled = False

    # Setup logging
    setup_logging(config.general.log_level, config.general.log_file)

    console.print(Panel(
        "[bold]LoL Game End Notifier[/bold]\n"
        "Monitors players and notifies when games end",
        border_style="blue",
    ))

    # Initialize
    state_mgr, sched = await initialize_app(config, simulate)

    if simulate:
        await run_simulation(config, state_mgr, sched, duration=120)
        await shutdown()
        return

    # Start web UI if enabled
    web_task = None
    if config.web_ui.enabled:
        web_task = asyncio.create_task(run_web_ui(config))
        console.print(f"[green]✓[/green] Web UI: http://{config.web_ui.host}:{config.web_ui.port}")

    # Run monitoring
    try:
        await run_monitoring(config)
    finally:
        if web_task:
            web_task.cancel()
            try:
                await web_task
            except asyncio.CancelledError:
                pass
        await shutdown()


@app.command()
def version():
    """Show version."""
    console.print("LoL Game End Notifier v1.0.0")


if __name__ == "__main__":
    app()