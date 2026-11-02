from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from coach.core.config import Settings
from coach.db.models import Base
from coach.main import create_app

ALLOWED_A = "a@example.com"
ALLOWED_B = "b@example.com"
PASSWORD = "correct-horse-battery"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        database_url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'test.sqlite'}"),
        redis_url=SecretStr("redis://localhost:6379/0"),
        encryption_keys=SecretStr(Fernet.generate_key().decode()),
        signup_allowlist=f"{ALLOWED_A}, {ALLOWED_B}",
        cookie_secure=False,
    )


@pytest.fixture
async def app(settings: Settings):
    application = create_app(settings)
    async with application.state.engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield application
    await application.state.engine.dispose()


@pytest.fixture
async def client(app) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


@pytest.fixture
async def db(app) -> AsyncIterator[AsyncSession]:
    async with app.state.sessionmaker() as session:
        yield session
