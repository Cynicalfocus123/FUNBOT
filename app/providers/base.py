"""Provider adapter contract.

The queue does not know *how* an order is fulfilled — only that some adapter
accepts it. That separation keeps platform-specific integrations (vendor APIs,
official OAuth clients, manual ops) out of the scheduling core.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from ..models import Order, Service


@dataclass(slots=True)
class DeliveryResult:
    """Outcome of handing one order to a provider."""

    accepted: bool
    provider_ref: str | None = None
    message: str = ""
    retryable: bool = True
    #: Provider took the order but has not finished it (async fulfilment).
    deferred: bool = False

    @classmethod
    def ok(
        cls, provider_ref: str | None = None, message: str = "", deferred: bool = False
    ) -> "DeliveryResult":
        return cls(True, provider_ref=provider_ref, message=message, deferred=deferred)

    @classmethod
    def rejected(cls, message: str, *, retryable: bool = False) -> "DeliveryResult":
        return cls(False, message=message, retryable=retryable)


class ProviderError(Exception):
    """Adapter failure carrying an explicit retry decision."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


class ProviderAdapter(ABC):
    """One integration, addressable by ``code`` from the catalog."""

    code: str = "base"
    name: str = "Base adapter"

    @abstractmethod
    async def deliver(self, order: Order, service: Service) -> DeliveryResult:
        """Attempt to fulfil ``order``; raise :class:`ProviderError` on failure."""

    async def health(self) -> bool:
        """Cheap liveness probe used by readiness checks."""
        return True

    async def aclose(self) -> None:
        """Release any pooled connections."""
        return None
