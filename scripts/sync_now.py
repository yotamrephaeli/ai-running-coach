"""Run one Garmin sync now, without waiting for the worker's schedule.

Usage: docker compose exec worker python scripts/sync_now.py
"""

import asyncio
from typing import Any

from coach.workers.main import shutdown, startup, sync_all_garmin


async def main() -> None:
    ctx: dict[str, Any] = {}
    await startup(ctx)
    try:
        await sync_all_garmin(ctx)
    finally:
        await shutdown(ctx)


asyncio.run(main())
