from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from caprover_mcp.client import CapRoverClient
from caprover_mcp.config import Settings
from caprover_mcp.service import CapRoverService

from .fake_caprover import FakeCapRover, app_definition


def make_settings(tmp_path: Path, **env: str) -> Settings:
    base = {
        "CAPROVER_URL": "https://captain.cr.example.com",
        "CAPROVER_PASSWORD": "pw",
        "CAPROVER_MCP_STATE_DIR": str(tmp_path / "state"),
        "CAPROVER_VERIFY_TIMEOUT": "60",
        "CAPROVER_HEALTH_PROBE": "off",  # tests never touch the network
    }
    base.update(env)
    return Settings.from_env(base)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds
        await asyncio.sleep(0)


@pytest.fixture
def fake() -> FakeCapRover:
    server = FakeCapRover()
    server.add_app(app_definition("web"))
    server.add_app(
        app_definition(
            "db",
            hasPersistentData=True,
            volumes=[{"containerPath": "/var/lib/postgresql/data", "volumeName": "db-data"}],
            ports=[{"hostPort": 5433, "containerPort": 5432}],
            notExposeAsWebApp=True,
        )
    )
    return server


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def make_service(tmp_path: Path, fake: FakeCapRover, clock: FakeClock):
    def factory(**env: str) -> CapRoverService:
        settings = make_settings(tmp_path, **env)
        client = CapRoverClient(settings, transport=fake.transport())
        return CapRoverService(settings, client, sleep=clock.sleep, clock=clock)

    return factory


def run(coro):
    return asyncio.run(coro)
