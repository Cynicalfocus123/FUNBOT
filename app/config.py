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

    # Free-order testing ------------------------------------------------------
    #: Owner-only switch: quantity-0 orders run the whole pipeline for free.
    test_mode: bool = False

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

    # Notifications -----------------------------------------------------------
    #: SMTP relay for notification emails. An empty host disables email: the
    #: outbox marks such rows ``failed`` with "smtp not configured".
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_starttls: bool = True
    #: Warn a customer when their wallet drops below this (integer cents).
    low_balance_cents: int = Field(default=1000, ge=0)

    # Referrals ---------------------------------------------------------------
    #: Commission paid to a referrer on a completed/partial order, in basis points.
    referral_commission_bps: int = Field(default=500, ge=0, le=10000)
    #: Smallest referral wallet withdrawal, in integer cents.
    referral_min_payout_cents: int = Field(default=1000, ge=1)
    #: Days a commission is held before it becomes withdrawable.
    referral_hold_days: int = Field(default=7, ge=0)

    # Delivery pacing ---------------------------------------------------------
    #: Minimum seconds between two order submissions to one provider, spread
    #: across ``worker_concurrency`` workers. Upstream SMM APIs throttle per
    #: key and ban it when hit with bursts, so the worker waits for this gate
    #: before sending instead of racing every queued order out at once.
    provider_pace_seconds: float = Field(default=15.0, ge=0)
    #: Extra jitter (seconds) added on top of ``provider_pace_seconds`` so a
    #: backlog spreads organically instead of hammering on an exact interval.
    provider_pace_jitter_seconds: float = Field(default=5.0, ge=0)

    # Scheduler ---------------------------------------------------------------
    #: Run the in-process job scheduler with the API (task 13).
    run_scheduler: bool = True
    scheduler_tick_seconds: float = Field(default=5.0, gt=0)
    provider_poll_interval_seconds: int = Field(default=120, ge=1)
    provider_balance_interval_seconds: int = Field(default=1800, ge=1)
    provider_sync_interval_seconds: int = Field(default=21600, ge=1)
    notification_send_interval_seconds: int = Field(default=30, ge=1)
    referral_release_interval_seconds: int = Field(default=3600, ge=1)
    #: How often the scheduler scans for due drip-feed runs (seconds). Each
    #: order's own ``drip_interval_minutes`` sets the gap between its runs.
    drip_feed_interval_seconds: int = Field(default=60, ge=1)
    #: Gap in minutes used for a drip-feed order that omits ``interval_minutes``.
    drip_feed_default_minutes: int = Field(default=45, ge=1)
    cleanup_interval_seconds: int = Field(default=86400, ge=1)
    stuck_order_interval_seconds: int = Field(default=900, ge=1)
    #: An ``awaiting`` order older than this is flagged to the admins.
    stuck_awaiting_hours: int = Field(default=48, ge=1)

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
