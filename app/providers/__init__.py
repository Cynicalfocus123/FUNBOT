"""Built-in provider adapters."""

from .base import DeliveryResult, ProviderAdapter, ProviderError
from .manual import ManualAdapter
from .registry import AdapterRegistry

__all__ = [
    "AdapterRegistry",
    "DeliveryResult",
    "ManualAdapter",
    "ProviderAdapter",
    "ProviderError",
]
