"""Standalone scheduler entry point: ``python -m app.run_scheduler``.

Use this when the API process should not run jobs itself (``SMM_RUN_SCHEDULER=false``).
Every process shares the ``job_runs`` row lock, so running several of these
against one database is safe: a job still executes only once per interval.
"""

from __future__ import annotations

import asyncio
import logging
import signal

from .config import Settings
from .db import Database
from .providers.registry import AdapterRegistry
from .queue_manager import QueueManager
from .scheduler import build_scheduler


async def run() -> None:
    settings = Settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)-8s %(name)s %(message)s",
    )
    db = Database(settings.database_path)
    await db.migrate()
    provider_rows = await db.fetchall("SELECT * FROM providers WHERE enabled = 1")
    registry = AdapterRegistry.from_settings(settings, provider_rows)
    queue = QueueManager(db, settings)
    scheduler = build_scheduler(db, queue, registry, settings)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, lambda: asyncio.create_task(scheduler.stop()))
        except NotImplementedError:  # pragma: no cover - Windows
            pass

    try:
        await scheduler.run_forever()
    finally:
        await scheduler.stop()
        await registry.aclose()
        await db.close()


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:  # pragma: no cover
        pass


if __name__ == "__main__":
    main()
