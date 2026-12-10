from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import get_settings
from app.database import get_session_factory, init_engine
from app.routers import admin, health, internal, student
from app.services.allocation import reconcile_state
from app.services.gpu_discovery import GPUDiscoveryService
from app.services.jupyterhub_client import JupyterHubClient

logger = logging.getLogger(__name__)


async def _reconcile_loop() -> None:
    settings = get_settings()
    interval = max(5, settings.reconcile_interval_seconds)
    while True:
        try:
            session_factory = get_session_factory()
            with session_factory() as db:
                reconcile_state(
                    db,
                    settings=settings,
                    discovery_service=GPUDiscoveryService(settings),
                    jupyterhub_client=JupyterHubClient(settings),
                )
        except Exception as exc:
            logger.warning("Background reconciler iteration failed: %s", exc)
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    init_engine(settings.database_url)

    # Initial discovery & restart reconciliation
    try:
        session_factory = get_session_factory()
        with session_factory() as db:
            reconcile_state(
                db,
                settings=settings,
                discovery_service=GPUDiscoveryService(settings),
                jupyterhub_client=JupyterHubClient(settings),
            )
    except Exception as exc:
        logger.warning("Startup reconciliation skipped or partial: %s", exc)

    task = None
    if settings.enable_background_reconciler:
        task = asyncio.create_task(_reconcile_loop())

    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


def create_app() -> FastAPI:
    app = FastAPI(
        title="Campus GPU Lab API",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.include_router(health.router)
    app.include_router(admin.router)
    app.include_router(student.router)
    app.include_router(internal.router)
    return app


app = create_app()
