"""The only place that talks to the job backend, so it can be replaced."""

from typing import Any

from arq.connections import ArqRedis, RedisSettings, create_pool

from coach.core.config import Settings


def redis_settings(settings: Settings) -> RedisSettings:
    return RedisSettings.from_dsn(settings.redis_url.get_secret_value())


async def enqueue(redis: ArqRedis, job: str, *args: Any) -> None:
    await redis.enqueue_job(job, *args)


async def connect(settings: Settings) -> ArqRedis:
    return await create_pool(redis_settings(settings))
