"""Runtime configuration.

Everything is overridable through environment variables using the ``SMM_``
prefix, optionally loaded from a ``.env`` file. Nothing in this module has
side effects at import time beyond reading the environment.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed application settings."""

    model_config = SettingsConfigDict(
        env_prefix="SMM_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Storage -----------------------------------------------------------------
    database_path: Path = Field(default=Path("data/panel.db"))

    # REST API ----------------------------------------------------------------
    api_host: str = "127.0.0.1"
    api_port: int = 8099
    embed_worker: bool = True
    worker_concurrency: int = Field(default=4, ge=1, le=64)

    # Retry / scheduling ------------------------------------------------------
    max_attempts: int = Field(default=5, ge=1, le=20)
    backoff_base_seconds: float = Field(default=2.0, gt=0)
    backoff_cap_seconds: float = Field(default=300.0, gt=0)
    claim_lease_seconds: int = Field(default=120, ge=10)
    poll_interval_seconds: float = Field(default=1.0, gt=0)
    delivery_timeout_seconds: float = Field(default=300.0, gt=0)

    # URL resolution ----------------------------------------------------------
    allow_url_expansion: bool = True
    url_expansion_timeout_seconds: float = Field(default=8.0, gt=0)
    max_redirect_hops: int = Field(default=5, ge=0, le=10)

    # Outbound HTTP -----------------------------------------------------------
    http_timeout_seconds: float = Field(default=20.0, gt=0)

    # Provider credentials ----------------------------------------------------
    provider_api_key: str | None = None
    provider_base_url: str | None = None
    #: Warn when a provider's balance drops below this (integer cents).
    provider_low_balance_cents: int = Field(default=2000, ge=0)

    #: When set, operator endpoints require ``X-Admin-Key``.
    admin_api_key: str | None = None

    # Authentication ----------------------------------------------------------
    #: Browser session lifetime in hours; also used as the cookie ``Max-Age``.
    session_ttl_hours: int = Field(default=168, ge=1)
    #: Send the session cookie with the ``Secure`` flag (enable behind HTTPS).
    cookie_secure: bool = False

    # Wallet ------------------------------------------------------------------
    #: Smallest accepted customer deposit request, in integer cents.
    min_deposit_cents: int = Field(default=100, ge=1)

    # Support tickets ----------------------------------------------------------
    #: Where ticket attachments are stored (random file names, never the upload name).
    ticket_upload_dir: Path = Field(default=Path("data/uploads/tickets"))
    #: Attachments accepted per reply.
    ticket_max_attachments: int = Field(default=3, ge=1, le=20)
    #: Largest accepted attachment, in bytes (2 MB).
    ticket_max_attachment_bytes: int = Field(default=2 * 1024 * 1024, ge=1024)

    # Rate limiting -----------------------------------------------------------
    #: Reseller API quota per API key, per minute (in memory, per process).
    rate_api_per_min: int = Field(default=120, ge=1)
    #: Quota for unauthenticated public routes, per client IP, per minute.
    rate_public_per_min: int = Field(default=60, ge=1)
    #: Quota for ``/auth/*``, per client IP, per minute.
    rate_auth_per_min: int = Field(default=10, ge=1)
    #: Honour ``X-Forwarded-For``: enable only behind a reverse proxy you control.
    trust_proxy_headers: bool = False

    log_level: str = "INFO"
