"""ARQ worker entry point: `arq coach.workers.main.WorkerSettings`."""

import logging
from typing import Any

from coach.core.config import get_settings
from coach.workers.queue import redis_settings

logger = logging.getLogger(__name__)


async def ping(_: dict[str, Any]) -> str:
    """Smoke-test job; real sync and review jobs arrive in Phases 3 and 5."""
    logger.info("worker ping")
    return "pong"


class WorkerSettings:
    functions = (ping,)
    redis_settings = redis_settings(get_settings())
