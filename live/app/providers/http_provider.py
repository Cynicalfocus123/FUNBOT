"""Generic HTTP fulfilment adapter.

A thin, well-behaved client for a third-party fulfilment API:

    POST {base_url}/orders        -> {"id": "...", "status": "pending|completed|failed"}
    GET  {base_url}/orders/{id}   -> {"id": "...", "status": "..."}

It is disabled unless both ``SMM_PROVIDER_BASE_URL`` and
``SMM_PROVIDER_API_KEY`` are configured. Retry classification is explicit:
transport errors and 5xx are retryable, 4xx (except 408/429) are not, so a
malformed order cannot spin forever in the queue.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from ..models import Order, Service
from .base import DeliveryResult, ProviderAdapter, ProviderError

log = logging.getLogger("panel.provider.http")

_TERMINAL_OK = {"completed", "complete", "done", "success", "delivered"}
_TERMINAL_BAD = {"failed", "error", "cancelled", "canceled", "rejected"}


class HttpProviderAdapter(ProviderAdapter):
    code = "http"
    name = "Generic HTTP fulfilment provider"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        timeout: float = 20.0,
        poll_interval: float = 3.0,
        poll_timeout: float = 240.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.timeout = timeout
        self.poll_interval = poll_interval
        self.poll_timeout = poll_timeout
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout,
            transport=transport,
            headers={
                "X-API-Key": api_key,
                "Accept": "application/json",
                "User-Agent": "service-panel/1.0",
            },
        )

    # -- ProviderAdapter ---------------------------------------------------
    async def deliver(self, order: Order, service: Service) -> DeliveryResult:
        payload = {
            "external_id": order.public_id,
            "service": service.code,
            "target": order.target_url,
            "target_id": order.target_id,
            "quantity": order.quantity,
        }
        try:
            response = await self._client.post(
                "/orders",
                json=payload,
                headers={"Idempotency-Key": order.public_id},
            )
        except httpx.HTTPError as exc:
            raise ProviderError(f"provider unreachable: {exc}", retryable=True) from exc

        if response.status_code in (408, 429) or response.status_code >= 500:
            raise ProviderError(
                f"provider returned HTTP {response.status_code}", retryable=True
            )
        if response.status_code >= 400:
            raise ProviderError(
                f"provider rejected order: HTTP {response.status_code} "
                f"{response.text[:300]}",
                retryable=False,
            )

        data = _json(response)
        provider_ref = str(data.get("id") or data.get("order_id") or "")
        if not provider_ref:
            raise ProviderError("provider response omitted an order id", retryable=True)

        status = str(data.get("status", "")).lower()
        if status in _TERMINAL_OK:
            return DeliveryResult.ok(provider_ref, message="provider reported success")
        if status in _TERMINAL_BAD:
            return DeliveryResult.rejected(
                f"provider reported {status}: {data.get('error', '')}", retryable=False
            )
        return DeliveryResult.ok(
            provider_ref, message=f"accepted, status={status or 'unknown'}", deferred=True
        )

    async def health(self) -> bool:
        try:
            async with asyncio.timeout(self.timeout):
                response = await self._client.get("/health")
            return response.status_code < 500
        except (httpx.HTTPError, TimeoutError):
            return False

    async def aclose(self) -> None:
        await self._client.aclose()

    # -- reconciliation ----------------------------------------------------
    async def poll(self, provider_ref: str) -> DeliveryResult:
        """Poll one provider order until terminal or the local timeout expires."""
        deadline = asyncio.get_running_loop().time() + self.poll_timeout
        while True:
            try:
                response = await self._client.get(f"/orders/{provider_ref}")
            except httpx.HTTPError as exc:
                raise ProviderError(f"poll failed: {exc}", retryable=True) from exc

            if response.status_code >= 500 or response.status_code in (408, 429):
                raise ProviderError(
                    f"provider returned HTTP {response.status_code}", retryable=True
                )
            if response.status_code >= 400:
                raise ProviderError(
                    f"poll rejected: HTTP {response.status_code}", retryable=False
                )

            data = _json(response)
            status = str(data.get("status", "")).lower()
            if status in _TERMINAL_OK:
                return DeliveryResult.ok(provider_ref, message="completed upstream")
            if status in _TERMINAL_BAD:
                return DeliveryResult.rejected(
                    f"provider reported {status}", retryable=False
                )

            if asyncio.get_running_loop().time() >= deadline:
                # Still running upstream; do not consume a retry attempt.
                return DeliveryResult.ok(
                    provider_ref, message="still processing upstream", deferred=True
                )
            await asyncio.sleep(self.poll_interval)


def _json(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError as exc:
        raise ProviderError("provider returned non-JSON body", retryable=True) from exc
    if not isinstance(data, dict):
        raise ProviderError("provider returned an unexpected JSON shape", retryable=True)
    return data
