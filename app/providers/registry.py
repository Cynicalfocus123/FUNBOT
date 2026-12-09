"""Adapter registry: maps a catalog ``provider_code`` to a live adapter."""

from __future__ import annotations

import logging
import os
from typing import Any, Iterable, Mapping

from ..config import Settings
from .base import ProviderAdapter
from .http_provider import HttpProviderAdapter
from .manual import ManualAdapter
from .smm_v2 import SmmV2Adapter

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
    def from_settings(
        cls,
        settings: Settings,
        providers: Iterable[Mapping[str, Any]] = (),
    ) -> "AdapterRegistry":
        """Build adapters from settings plus the enabled provider rows.

        ``providers`` are rows of the ``providers`` table. A row with
        ``adapter = "smm_v2"`` names its key through ``api_key_env`` (the NAME
        of an environment variable); the key itself is never stored in the
        database.
        """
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

        for row in providers:
            if str(row["adapter"]) != "smm_v2" or not bool(row["enabled"]):
                continue
            code = str(row["code"])
            base_url = row["base_url"]
            env_name = row["api_key_env"]
            api_key = os.environ.get(str(env_name)) if env_name else None
            if not base_url or not api_key:
                log.warning(
                    "smm_v2 provider %s skipped: base_url or API key env var missing",
                    code,
                )
                continue
            try:
                adapters.append(
                    SmmV2Adapter(
                        provider_code=code,
                        name=str(row["name"]),
                        base_url=str(base_url),
                        api_key=str(api_key),
                        timeout=settings.http_timeout_seconds,
                    )
                )
            except ValueError as exc:
                # The message never contains the key.
                log.error("smm_v2 provider %s skipped: %s", code, exc)
                continue
        return cls(adapters)
