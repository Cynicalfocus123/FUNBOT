"""Standalone worker entry point: ``python -m app.run_worker``.

Use this when the API process should stay responsive and delivery is scaled
out separately. Both processes share the SQLite database (WAL mode).
"""

from __future__ import annotations

import asyncio
import logging
import signal

from .config import Settings
from .db import Database
from .providers.registry import AdapterRegistry
from .queue_manager import QueueManager
from .worker import WorkerPool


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
    pool = WorkerPool(db, queue, registry, settings)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, lambda: asyncio.create_task(pool.stop()))
        except NotImplementedError:  # pragma: no cover - Windows
            pass

    try:
        await pool.run_forever()
    finally:
        await pool.stop()
        await registry.aclose()
        await db.close()


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:  # pragma: no cover
        pass


if __name__ == "__main__":
    main()
