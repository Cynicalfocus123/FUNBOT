"""Adapter for the common SMM-panel provider API.

The API is a single form-encoded POST endpoint: the request body always carries
``key`` (the provider API key) and ``action``; action-specific fields are added
on top. Supported actions: ``services``, ``add``, ``status`` (single or up to
100 ids), ``balance``, ``refill`` and ``cancel``.

Design notes
------------
* The API key lives only in the request body. It is never logged and never put
  into an exception message.
* The base URL must be HTTPS and resolve to a public address (same SSRF guard
  used by the URL resolver), so a provider cannot be pointed at localhost.
* Transport errors and 5xx are retryable; provider-declared errors (for example
  "Not enough funds" or "Incorrect service ID") are not.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

from ..models import Order, Service
from .base import DeliveryResult, ProviderAdapter, ProviderError
from ..urlresolver import is_public_host

log = logging.getLogger("panel.provider.smm_v2")

#: Max ids accepted by one batch ``status`` call.
MAX_STATUS_BATCH = 100

_STATUS_MAP = {
    "pending": "awaiting",
    "in progress": "awaiting",
    "inprogress": "awaiting",
    "processing": "awaiting",
    "completed": "completed",
    "complete": "completed",
    "partial": "partial",
    "canceled": "cancelled",
    "cancelled": "cancelled",
}

_RETRYABLE_MARKERS = ("temporar", "try again", "timeout", "timed out", "busy")


@dataclass(slots=True)
class ProviderOrderStatus:
    """One provider order, normalised to the panel's status vocabulary."""

    provider_ref: str
    status: str            # awaiting | completed | partial | cancelled
    raw_status: str
    remains: int | None = None
    start_count: int | None = None


def amount_to_cents(value: Any) -> int:
    """Convert a provider amount (e.g. ``"1.50"``) to integer cents."""
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return 0
    if not amount.is_finite():
        return 0
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def map_status(raw_status: str) -> str | None:
    """Map a provider status string, or ``None`` when unknown."""
    normalised = " ".join(str(raw_status).strip().lower().split())
    return _STATUS_MAP.get(normalised)


def _optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _retryable_message(message: str) -> bool:
    lowered = message.lower()
    return any(marker in lowered for marker in _RETRYABLE_MARKERS)


class SmmV2Adapter(ProviderAdapter):
    """One SMM-panel provider account."""

    code = "smm_v2"
    name = "SMM panel API v2"

    def __init__(
        self,
        *,
        provider_code: str = "smm_v2",
        name: str | None = None,
        base_url: str,
        api_key: str,
        timeout: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
        host_guard: Callable[[str], bool] | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("provider API key is required")
        parts = urlsplit(base_url)
        if parts.scheme != "https":
            raise ValueError("provider base_url must use https")
        host = parts.hostname
        guard = host_guard or is_public_host
        if not host or not guard(host):
            raise ValueError("provider base_url must resolve to a public address")

        self.code = provider_code
        self.name = name or f"SMM provider {provider_code}"
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._api_key = api_key
        self._client = httpx.AsyncClient(
            base_url=self.base_url + "/",
            timeout=timeout,
            transport=transport,
        )

    # -- transport ---------------------------------------------------------
    async def _post(self, action: str, **fields: Any) -> Any:
        data = {"key": self._api_key, "action": action}
        for key, value in fields.items():
            if value is None:
                continue
            data[key] = str(value)
        try:
            response = await self._client.post("", data=data)
        except httpx.HTTPError as exc:
            # Never interpolate the exception URL/body: the key is in the form.
            raise ProviderError(
                f"provider unreachable during {action}", retryable=True
            ) from exc

        if response.status_code in (408, 429) or response.status_code >= 500:
            raise ProviderError(
                f"provider returned HTTP {response.status_code} during {action}",
                retryable=True,
            )
        if response.status_code >= 400:
            raise ProviderError(
                f"provider rejected {action}: HTTP {response.status_code}",
                retryable=False,
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError(
                f"provider returned non-JSON during {action}", retryable=True
            ) from exc

        if isinstance(payload, dict) and payload.get("error"):
            message = str(payload["error"])[:300]
            raise ProviderError(
                f"provider error during {action}: {message}",
                retryable=_retryable_message(message),
            )
        return payload

    # -- actions -----------------------------------------------------------
    async def services(self) -> list[dict[str, Any]]:
        payload = await self._post("services")
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict) and isinstance(payload.get("data"), list):
            return [item for item in payload["data"] if isinstance(item, dict)]
        raise ProviderError("provider returned an unexpected services payload", retryable=True)

    async def add(
        self,
        *,
        service_id: str,
        link: str,
        quantity: int,
        runs: int | None = None,
        interval: int | None = None,
    ) -> str:
        payload = await self._post(
            "add",
            service=service_id,
            link=link,
            quantity=quantity,
            runs=runs,
            interval=interval,
        )
        order_id = payload.get("order") if isinstance(payload, dict) else None
        if order_id is None or str(order_id).strip() == "":
            raise ProviderError("provider response omitted an order id", retryable=True)
        return str(order_id)

    async def status(self, provider_ref: str) -> ProviderOrderStatus:
        payload = await self._post("status", order=provider_ref)
        return self._single_status(payload, str(provider_ref))

    async def status_many(
        self, provider_refs: list[str] | tuple[str, ...]
    ) -> dict[str, ProviderOrderStatus]:
        ids = [str(ref) for ref in provider_refs]
        if not ids:
            return {}
        if len(ids) > MAX_STATUS_BATCH:
            raise ValueError(f"at most {MAX_STATUS_BATCH} ids per status call")
        payload = await self._post("status", orders=",".join(ids))
        data = payload.get("data") if isinstance(payload, dict) else None
        result: dict[str, ProviderOrderStatus] = {}
        if isinstance(data, dict):
            for key, item in data.items():
                if isinstance(item, dict):
                    result[str(key)] = self._status_from(item, str(key))
        elif isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                ref = str(item.get("order") or item.get("id") or "")
                if ref:
                    result[ref] = self._status_from(item, ref)
        elif isinstance(payload, dict) and "status" in payload:
            for ref in ids:
                result[ref] = self._status_from(payload, ref)
        return result

    async def balance(self) -> int:
        payload = await self._post("balance")
        value = payload.get("balance") if isinstance(payload, dict) else None
        return amount_to_cents(value)

    async def refill(self, provider_ref: str) -> dict[str, Any]:
        payload = await self._post("refill", order=provider_ref)
        return payload if isinstance(payload, dict) else {}

    async def cancel(self, provider_refs: list[str] | tuple[str, ...]) -> Any:
        ids = [str(ref) for ref in provider_refs]
        return await self._post("cancel", orders=",".join(ids))

    # -- ProviderAdapter ---------------------------------------------------
    async def deliver(self, order: Order, service: Service) -> DeliveryResult:
        service_id = service.provider_service_id
        if not service_id:
            raise ProviderError(
                f"service {service.code} is not linked to a provider service id",
                retryable=False,
            )
        provider_ref = await self.add(
            service_id=str(service_id),
            link=order.target_url,
            quantity=order.quantity,
            runs=order.drip_runs,
            interval=order.drip_interval_minutes,
        )
        return DeliveryResult.ok(
            provider_ref, message="accepted by provider", deferred=True
        )

    async def health(self) -> bool:
        try:
            await self.balance()
            return True
        except ProviderError:
            return False

    async def aclose(self) -> None:
        await self._client.aclose()

    # -- response parsing --------------------------------------------------
    def _status_from(self, item: dict[str, Any], provider_ref: str) -> ProviderOrderStatus:
        raw_status = str(item.get("status", "")).strip()
        mapped = map_status(raw_status)
        if mapped is None:
            log.warning(
                "unknown provider status %r for order %s; keeping awaiting",
                raw_status,
                provider_ref,
            )
            mapped = "awaiting"
        return ProviderOrderStatus(
            provider_ref=provider_ref,
            status=mapped,
            raw_status=raw_status,
            remains=_optional_int(item.get("remains")),
            start_count=_optional_int(item.get("start_count")),
        )

    def _single_status(
        self, payload: Any, provider_ref: str
    ) -> ProviderOrderStatus:
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, dict):
            item = data.get(provider_ref)
            if item is None and len(data) == 1:
                item = next(iter(data.values()))
            if isinstance(item, dict):
                return self._status_from(item, provider_ref)
        if isinstance(payload, dict) and "status" in payload:
            return self._status_from(payload, provider_ref)
        raise ProviderError("provider returned an unexpected status payload", retryable=True)
