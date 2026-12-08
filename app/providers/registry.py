"""Adapter registry: maps a catalog ``provider_code`` to a live adapter."""

from __future__ import annotations

import logging
from typing import Iterable

from ..config import Settings
from .base import ProviderAdapter
from .http_provider import HttpProviderAdapter
from .manual import ManualAdapter

log = logging.getLogger("panel.providers")


class UnknownProvider(KeyError):
    """Catalog references a provider that is not registered."""


class AdapterRegistry:
    def __init__(self, adapters: Iterable[ProviderAdapter] = ()) -> None:
        self._adapters: dict[str, ProviderAdapter] = {}
        for adapter in adapters:
            self.register(adapter)

    def register(self, adapter: ProviderAdapter) -> None:
        if adapter.code in self._adapters:
            raise ValueError(f"adapter already registered: {adapter.code}")
        self._adapters[adapter.code] = adapter

    def get(self, code: str) -> ProviderAdapter:
        try:
            return self._adapters[code]
        except KeyError as exc:
            raise UnknownProvider(code) from exc

    def codes(self) -> list[str]:
        return sorted(self._adapters)

    async def aclose(self) -> None:
        for adapter in self._adapters.values():
            await adapter.aclose()

    @classmethod
    def from_settings(cls, settings: Settings) -> "AdapterRegistry":
        adapters: list[ProviderAdapter] = [ManualAdapter()]
        if settings.provider_base_url and settings.provider_api_key:
            adapters.append(
                HttpProviderAdapter(
                    base_url=settings.provider_base_url,
                    api_key=settings.provider_api_key,
                    timeout=settings.http_timeout_seconds,
                )
            )
            log.info("HTTP provider adapter enabled: %s", settings.provider_base_url)
        else:
            log.info("HTTP provider adapter not configured; manual only")
        return cls(adapters)
