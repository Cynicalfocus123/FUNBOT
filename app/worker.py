"""Worker pool: polls the queue and dispatches orders to provider adapters.

Failure semantics live here, in one place:

* ``DeliveryResult.deferred``   -> order becomes ``awaiting`` (provider owns it)
* ``DeliveryResult.accepted``   -> order becomes ``completed``
* ``DeliveryResult.rejected``   -> ``fail`` with the result's retryability
* ``ProviderError``             -> ``fail`` honouring ``retryable``
* unexpected exception / timeout -> retryable failure, full traceback logged

Long-running deliveries renew their lease on a background task so the reaper
cannot steal an order that is still being worked on.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import random
import socket
import time
import uuid
from dataclasses import replace
from typing import AsyncIterator

from .config import Settings
from .db import Database
from .models import Order, Service
from .providers.base import DeliveryResult, ProviderAdapter, ProviderError
from .providers.registry import AdapterRegistry, UnknownProvider
from .queue_manager import QueueManager
from .util import dumps, iso

log = logging.getLogger("panel.worker")


class ProviderPacer:
    """Spaces order submissions out per provider so bursts do not get banned.

    Upstream SMM providers throttle every API key and ban it on spikes, so a
    backlog of queued orders must not race out at once. Each provider gets an
    interval of ``provider_pace_seconds`` (+ jitter) between two submissions.
    Callers reserve their slot *before* sleeping, so four workers that claim
    four orders at the same instant get four different slots instead of all
    passing an "is anyone else waiting?" check.

    The wait is timestamp-based rather than lock-based, so it survives a stuck
    delivery (a wedged HTTP call cannot hold the gate hostage) and naturally
    spreads across ``worker_concurrency`` workers. The lock only guards the
    reservation, never the sleep itself.
    """

    def __init__(self, settings: Settings) -> None:
        self._pace = settings.provider_pace_seconds
        self._jitter = settings.provider_pace_jitter_seconds
        #: ``provider_code`` -> monotonic timestamp of the next reserved slot.
        self._last: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def wait(self, provider_code: str) -> None:
        """Reserve and wait for this order's submission slot.

        The next due time is computed and stored under a lock, so concurrent
        callers cannot reserve the same slot. A caller that finds the reserved
        time in the past (idle queue) goes immediately.
        """
        async with self._lock:
            now = time.monotonic()
            last = self._last.get(provider_code)
            slot = now if last is None else max(
                now, last + self._pace + random.uniform(0.0, self._jitter)
            )
            self._last[provider_code] = slot
        delay = slot - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)


class WorkerPool:
    def __init__(
        self,
        db: Database,
        queue: QueueManager,
        registry: AdapterRegistry,
        settings: Settings,
        *,
        name: str | None = None,
    ) -> None:
        self.db = db
        self.queue = queue
        self.registry = registry
        self.settings = settings
        self.name = name or f"{socket.gethostname()}-{os.getpid()}"
        self._pacer = ProviderPacer(settings)
        self._tasks: list[asyncio.Task[None]] = []
        self._stopping = asyncio.Event()
        self._processed = 0

    # -- lifecycle ---------------------------------------------------------
    @property
    def is_running(self) -> bool:
        """True while the pool has live loops claiming orders."""
        return not self._stopping.is_set() and any(
            not task.done() for task in self._tasks
        )

    async def start(self) -> None:
        # Drop loops that already exited (a crash, or a stop that is finishing)
        # so a start request actually spawns a fresh set.
        self._tasks = [task for task in self._tasks if not task.done()]
        if self._tasks:
            return
        # A previous stop left the cancellation flag set; clear it so a restart
        # from the admin panel (or env toggle) actually runs instead of exiting.
        self._stopping.clear()
        for index in range(self.settings.worker_concurrency):
            self._tasks.append(
                asyncio.create_task(
                    self._loop(f"{self.name}-w{index}"), name=f"worker-{index}"
                )
            )
        self._tasks.append(asyncio.create_task(self._reaper_loop(), name="reaper"))
        log.info(
            "worker pool started: %s workers, adapters=%s",
            self.settings.worker_concurrency,
            self.registry.codes(),
        )

    async def stop(self) -> None:
        self._stopping.set()
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        log.info("worker pool stopped after %s order(s)", self._processed)

    async def run_forever(self) -> None:
        """Standalone worker entry point (SIGINT/SIGTERM friendly)."""
        await self.start()
        try:
            await self._stopping.wait()
        except asyncio.CancelledError:
            pass
        finally:
            await self.stop()

    # -- loops -------------------------------------------------------------
    async def _loop(self, worker_id: str) -> None:
        while not self._stopping.is_set():
            try:
                orders = await self.queue.claim(worker_id, limit=1)
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover - transient DB contention
                log.exception("claim failed")
                await self._sleep(self.settings.poll_interval_seconds)
                continue

            if not orders:
                await self._sleep(self.settings.poll_interval_seconds)
                continue

            await self._process(orders[0], worker_id)

    async def _reaper_loop(self) -> None:
        while not self._stopping.is_set():
            await self._sleep(max(5.0, self.settings.claim_lease_seconds / 3))
            try:
                await self.queue.reap_expired_leases()
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover
                log.exception("lease reaper failed")

    async def _sleep(self, seconds: float) -> None:
        """Sleep, but wake immediately when shutdown is requested."""
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._stopping.wait(), timeout=seconds)

    # -- one order ---------------------------------------------------------
    async def _process(self, order: Order, worker_id: str) -> None:
        service = await self._load_service(order)
        if service is None:
            await self.queue.fail(order.id, f"service {order.service_code!r} unavailable")
            await self._log("error", worker_id, order.id, "service unavailable")
            return

        try:
            adapter = self.registry.get(service.provider_code)
        except UnknownProvider:
            await self.queue.fail(
                order.id, f"provider {service.provider_code!r} is not registered",
                retryable=False,
            )
            await self._log(
                "error", worker_id, order.id, f"provider {service.provider_code!r} missing"
            )
            return

        await self._log("info", worker_id, order.id, "delivery started")

        # Submission pacing happens inside the lease (see below): claiming an
        # order and waiting out the provider interval must not let the reaper
        # steal it mid-wait, and ``_lease_keeper`` renews throughout.
        try:
            async with self._lease_keeper(order.id, worker_id):
                # Reserve and wait for this provider's next submission slot;
                # the reservation is taken at wait() time, not after delivery.
                await self._pacer.wait(service.provider_code)
                result = await asyncio.wait_for(
                    self._deliver(order, service, adapter),
                    timeout=self.settings.delivery_timeout_seconds,
                )
        except asyncio.TimeoutError:
            await self.queue.fail(
                order.id,
                f"delivery timed out after {self.settings.delivery_timeout_seconds:.0f}s",
                retryable=True,
            )
            await self._log("error", worker_id, order.id, "delivery timed out")
            return
        except ProviderError as exc:
            await self.queue.fail(order.id, str(exc), retryable=exc.retryable)
            await self._log("warning", worker_id, order.id, f"provider error: {exc}")
            return
        except asyncio.CancelledError:
            # Shutting down mid-delivery: leave the order to the reaper.
            raise
        except Exception as exc:  # noqa: BLE001 - isolate one bad adapter
            log.exception("unhandled adapter failure for order %s", order.public_id)
            await self.queue.fail(order.id, f"{type(exc).__name__}: {exc}", retryable=True)
            await self._log("error", worker_id, order.id, f"unhandled error: {exc}")
            return

        self._processed += 1
        await self._apply_result(order, service, result, worker_id)

    async def _apply_result(
        self,
        order: Order,
        service: Service,
        result: DeliveryResult,
        worker_id: str,
    ) -> None:
        if not result.accepted:
            await self.queue.fail(order.id, result.message, retryable=result.retryable)
            await self._log(
                "warning", worker_id, order.id, f"rejected: {result.message}"
            )
            return

        if result.deferred:
            await self.queue.mark_awaiting(
                order.id,
                provider_ref=result.provider_ref or f"{service.provider_code}-{order.public_id[:10]}",
                note=result.message or None,
            )
            await self._log(
                "info", worker_id, order.id,
                f"deferred to {service.provider_code}: {result.provider_ref}",
            )
            return

        await self.queue.complete(
            order.id,
            provider_ref=result.provider_ref,
            note=result.message or None,
        )
        await self._log("info", worker_id, order.id, "delivery completed")

    async def _deliver(
        self, order: Order, service: Service, adapter: ProviderAdapter
    ) -> DeliveryResult:
        """Deliver through the primary adapter, with one fallback attempt.

        A non-retryable primary rejection (e.g. "Incorrect service ID") is
        retried once through the service's fallback provider when configured.
        """
        try:
            return await adapter.deliver(order, service)
        except ProviderError as exc:
            if exc.retryable or not service.fallback_provider_code:
                raise
            try:
                fallback = self.registry.get(service.fallback_provider_code)
            except UnknownProvider:
                raise exc
            log.warning(
                "primary provider %s rejected order %s (%s); trying fallback %s",
                service.provider_code,
                order.public_id,
                exc,
                service.fallback_provider_code,
            )
            fallback_service = replace(
                service,
                provider_code=service.fallback_provider_code,
                provider_service_id=service.fallback_provider_service_id,
            )
            return await fallback.deliver(order, fallback_service)

    async def _load_service(self, order: Order) -> Service | None:
        row = await self.db.get_service(order.service_code)
        if row is None or not row["enabled"]:
            return None
        return Service.from_row(row)

    @contextlib.asynccontextmanager
    async def _lease_keeper(self, order_id: int, worker_id: str) -> AsyncIterator[None]:
        """Renew the lease every ``claim_lease_seconds / 2`` while delivering."""
        interval = max(1.0, self.settings.claim_lease_seconds / 2)

        async def renew() -> None:
            while True:
                await asyncio.sleep(interval)
                try:
                    alive = await self.queue.heartbeat(order_id, worker_id)
                    if not alive:
                        log.warning("lease lost for order %s", order_id)
                        return
                except asyncio.CancelledError:
                    raise
                except Exception:  # pragma: no cover
                    log.exception("heartbeat failed for order %s", order_id)

        task = asyncio.create_task(renew())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    # -- observability -----------------------------------------------------
    async def _log(
        self, level: str, worker_id: str, order_id: int | None, message: str
    ) -> None:
        try:
            await self.db.execute(
                "INSERT INTO execution_log (at, level, source, order_id, message, payload)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (iso(), level, worker_id, order_id, message[:1000], dumps({"kind": "worker"})),
            )
        except Exception:  # pragma: no cover - logging must never break delivery
            log.exception("could not persist execution log")

    # -- deterministic helpers (tests / CLI) --------------------------------
    async def drain(self, max_orders: int = 100, worker_id: str | None = None) -> int:
        """Process due orders until the queue is empty or ``max_orders`` reached."""
        worker = worker_id or f"{self.name}-drain"
        processed = 0
        while processed < max_orders:
            orders = await self.queue.claim(worker, limit=1)
            if not orders:
                break
            await self._process(orders[0], worker)
            processed += 1
        return processed

    async def complete_awaiting(
        self, order_id: int, *, provider_ref: str | None = None, note: str | None = None
    ) -> None:
        """Operator confirmation for orders sitting in ``awaiting``."""
        await self.queue.complete(order_id, provider_ref=provider_ref, note=note)
