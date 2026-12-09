"""Provider synchronisation: status polling, catalog import and balance checks.

Every order transition goes through :class:`QueueManager`, so provider-driven
completions, partial deliveries and cancellations keep the audit trail and the
automatic refunds working exactly like local transitions.
"""

from __future__ import annotations

import logging
import re
from typing import Any

import aiosqlite

from .audit import record as audit_record
from .config import Settings
from .db import Database
from .models import Platform, TargetKind
from .notify.outbox import maybe_provider_low_balance
from .providers.base import ProviderError
from .providers.registry import AdapterRegistry, UnknownProvider
from .providers.smm_v2 import MAX_STATUS_BATCH, amount_to_cents
from .queue_manager import QueueManager
from .util import iso
from .wallet import ceil_div

log = logging.getLogger("panel.provider_sync")

_DEFAULT_REFILL_DAYS = 30


# --------------------------------------------------------------------------- #
# Status polling
# --------------------------------------------------------------------------- #
async def poll_open_orders(
    db: Database,
    queue: QueueManager,
    registry: AdapterRegistry,
    *,
    actor: Any = None,
) -> int:
    """Poll every ``awaiting`` order and apply the provider's reported status.

    Returns the number of orders whose local status changed.
    """
    rows = await db.fetchall(
        "SELECT o.id, o.provider_ref, o.quantity, s.provider_code"
        " FROM orders o JOIN services s ON s.code = o.service_code"
        " WHERE o.status = 'awaiting' AND o.provider_ref IS NOT NULL"
        " ORDER BY o.id"
    )
    groups: dict[str, list[Any]] = {}
    for row in rows:
        groups.setdefault(str(row["provider_code"]), []).append(row)

    changed = 0
    for provider_code, items in groups.items():
        try:
            adapter = registry.get(provider_code)
        except UnknownProvider:
            log.warning("awaiting orders reference unknown provider %s", provider_code)
            continue
        status_many = getattr(adapter, "status_many", None)
        if status_many is None:
            continue
        for start in range(0, len(items), MAX_STATUS_BATCH):
            chunk = items[start : start + MAX_STATUS_BATCH]
            refs = [str(item["provider_ref"]) for item in chunk]
            try:
                statuses = await status_many(refs)
            except ProviderError as exc:
                log.warning(
                    "provider %s status poll failed: %s", provider_code, exc
                )
                continue
            for item in chunk:
                changed += await _apply_provider_status(
                    queue, item, statuses.get(str(item["provider_ref"])), actor
                )
    return changed


async def _apply_provider_status(
    queue: QueueManager,
    item: Any,
    status: Any,
    actor: Any,
) -> int:
    if status is None:
        return 0
    order = await queue.get(int(item["id"]))
    if order is None or order.status.value != "awaiting":
        return 0
    ref = order.provider_ref
    try:
        if status.status == "completed":
            await queue.complete(
                order.id,
                provider_ref=ref,
                note="provider reported completed",
                actor=actor,
            )
            return 1
        if status.status == "partial":
            if status.remains is None:
                log.warning(
                    "provider reported partial for order %s without remains; keeping awaiting",
                    order.public_id,
                )
                return 0
            delivered = max(0, min(order.quantity, order.quantity - int(status.remains)))
            await queue.mark_partial(order.id, delivered, actor=actor)
            return 1
        if status.status == "cancelled":
            cancelled = await queue.cancel(
                order.id, reason="cancelled by provider", actor=actor
            )
            return 1 if cancelled else 0
    except KeyError:
        # The order moved on between the poll and the update.
        return 0
    return 0


# --------------------------------------------------------------------------- #
# Catalog import / price sync
# --------------------------------------------------------------------------- #
async def sync_services(
    db: Database,
    provider_code: str,
    adapter: Any,
    *,
    settings: Settings | None = None,
    actor: Any = None,
) -> dict[str, int]:
    """Import one provider's catalog, matched by upstream service id."""
    provider = await db.get_provider(provider_code)
    if provider is None:
        raise KeyError(f"unknown provider {provider_code!r}")
    markup_bps = int(provider["markup_bps"] or 0)

    try:
        upstream = await adapter.services()
    except ProviderError as exc:
        await db.execute(
            "UPDATE providers SET last_error = ?, last_sync_at = ? WHERE code = ?",
            (str(exc)[:500], iso(), provider_code),
        )
        raise

    now = iso()
    created = updated = disabled = 0
    async with db.transaction() as conn:
        seen: set[str] = set()
        for item in upstream:
            upstream_id = str(
                item.get("service") or item.get("service_id") or item.get("id") or ""
            ).strip()
            if not upstream_id:
                continue
            seen.add(upstream_id)

            name = str(item.get("name") or f"Service {upstream_id}").strip()[:200]
            category_name = (
                str(item.get("category") or "Uncategorised").strip()[:100]
                or "Uncategorised"
            )
            platform = _infer_platform(name, category_name)
            target_kind, action = _infer_kind_action(name)
            rate_cents = amount_to_cents(item.get("rate"))
            price_cents = ceil_div(rate_cents * (10000 + markup_bps), 10000)
            min_quantity = _positive_int(item.get("min"), 1)
            max_quantity = _positive_int(item.get("max"), max(min_quantity, 1_000_000))
            if max_quantity < min_quantity:
                max_quantity = min_quantity
            refill_days = _positive_int(item.get("refill_days"), 0)
            if refill_days == 0 and _truthy(item.get("refill")):
                refill_days = _DEFAULT_REFILL_DAYS
            drip_allowed = 1 if _truthy(item.get("dripfeed") or item.get("drip_feed")) else 0
            cancel_allowed = 0 if _falsey(item.get("cancel")) else 1
            category_id = await _ensure_category(
                conn, platform.value, category_name, now
            )

            async with conn.execute(
                "SELECT code FROM services"
                " WHERE provider_code = ? AND provider_service_id = ?",
                (provider_code, upstream_id),
            ) as cur:
                existing = await cur.fetchone()

            if existing is not None:
                await conn.execute(
                    "UPDATE services SET name = ?, platform = ?, target_kind = ?,"
                    " action = ?, category_id = ?, min_quantity = ?, max_quantity = ?,"
                    " cost_per_1000_cents = ?, price_per_1000_cents = ?,"
                    " refill_days = ?, drip_feed_allowed = ?, cancel_allowed = ?"
                    " WHERE code = ?",
                    (
                        name,
                        platform.value,
                        target_kind.value,
                        action,
                        category_id,
                        min_quantity,
                        max_quantity,
                        rate_cents,
                        price_cents,
                        refill_days,
                        drip_allowed,
                        cancel_allowed,
                        existing["code"],
                    ),
                )
                updated += 1
                continue

            code = await _unique_service_code(conn, provider_code, upstream_id)
            public_id = await _next_public_id(conn)
            await conn.execute(
                "INSERT INTO services (code, platform, target_kind, action, name,"
                " description, min_quantity, max_quantity, price_per_1000_cents,"
                " provider_code, enabled, created_at, public_id, category_id,"
                " cost_per_1000_cents, refill_days, drip_feed_allowed, cancel_allowed,"
                " provider_service_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    platform.value,
                    target_kind.value,
                    action,
                    name,
                    str(item.get("description") or "")[:1000],
                    min_quantity,
                    max_quantity,
                    price_cents,
                    provider_code,
                    now,
                    public_id,
                    category_id,
                    rate_cents,
                    refill_days,
                    drip_allowed,
                    cancel_allowed,
                    upstream_id,
                ),
            )
            created += 1

        if seen:
            placeholders = ",".join("?" for _ in seen)
            cursor = await conn.execute(
                "UPDATE services SET enabled = 0 WHERE provider_code = ?"
                " AND provider_service_id IS NOT NULL"
                f" AND provider_service_id NOT IN ({placeholders})",
                (provider_code, *sorted(seen)),
            )
        else:
            cursor = await conn.execute(
                "UPDATE services SET enabled = 0 WHERE provider_code = ?"
                " AND provider_service_id IS NOT NULL",
                (provider_code,),
            )
        disabled = cursor.rowcount or 0

        await conn.execute(
            "UPDATE providers SET last_sync_at = ?, last_error = NULL WHERE code = ?",
            (now, provider_code),
        )
        summary = {
            "created": created,
            "updated": updated,
            "disabled": disabled,
            "upstream": len(upstream),
        }
        await audit_record(
            conn,
            actor=actor,
            action="provider.services_sync",
            entity_type="provider",
            entity_id=provider_code,
            after=summary,
        )
    log.info(
        "provider %s catalog synced: %s created, %s updated, %s disabled",
        provider_code,
        created,
        updated,
        disabled,
    )
    return summary


# --------------------------------------------------------------------------- #
# Balance
# --------------------------------------------------------------------------- #
async def check_balance(
    db: Database,
    provider_code: str,
    adapter: Any,
    *,
    settings: Settings,
) -> int:
    """Store the provider balance and warn when it is running low."""
    try:
        balance_cents = await adapter.balance()
    except ProviderError as exc:
        await db.execute(
            "UPDATE providers SET last_error = ?, balance_checked_at = ? WHERE code = ?",
            (str(exc)[:500], iso(), provider_code),
        )
        raise

    now = iso()
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE providers SET balance_cents = ?, balance_checked_at = ?,"
            " last_error = NULL WHERE code = ?",
            (balance_cents, now, provider_code),
        )
        # Same transaction: the balance and the "balance is low" alert agree.
        await maybe_provider_low_balance(
            conn, provider_code, balance_cents, settings
        )
    if balance_cents < settings.provider_low_balance_cents:
        log.warning(
            "provider %s balance is low: %s cents (threshold %s)",
            provider_code,
            balance_cents,
            settings.provider_low_balance_cents,
        )
    return balance_cents


# --------------------------------------------------------------------------- #
# Catalog inference helpers
# --------------------------------------------------------------------------- #
def _infer_platform(*texts: str) -> Platform:
    haystack = " ".join(texts).lower()
    if "tiktok" in haystack:
        return Platform.TIKTOK
    if "youtube" in haystack or "youtu" in haystack:
        return Platform.YOUTUBE
    if "twitter" in haystack or " x " in f" {haystack} ":
        return Platform.TWITTER
    if "facebook" in haystack or " fb " in f" {haystack} ":
        return Platform.FACEBOOK
    return Platform.INSTAGRAM


def _infer_kind_action(name: str) -> tuple[TargetKind, str]:
    lowered = name.lower()
    if "subscriber" in lowered or "member" in lowered:
        return TargetKind.CHANNEL, "subscribe"
    if "follower" in lowered:
        return TargetKind.PROFILE, "follow"
    if "view" in lowered or "watch" in lowered:
        return TargetKind.VIDEO, "view"
    if "story" in lowered:
        return TargetKind.STORY, "view"
    if "comment" in lowered:
        return TargetKind.POST, "comment"
    if "share" in lowered:
        return TargetKind.POST, "share"
    if "like" in lowered or "reaction" in lowered:
        return TargetKind.POST, "like"
    return TargetKind.PROFILE, "follow"


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _falsey(value: Any) -> bool:
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value == 0
    return str(value).strip().lower() in {"0", "false", "no", "off"}


def _positive_int(value: Any, default: int) -> int:
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


async def _ensure_category(
    conn: aiosqlite.Connection, platform: str, name: str, now: str
) -> int:
    async with conn.execute(
        "SELECT id FROM categories WHERE platform = ? AND name = ?",
        (platform, name),
    ) as cur:
        row = await cur.fetchone()
    if row is not None:
        return int(row["id"])
    cursor = await conn.execute(
        "INSERT INTO categories (platform, name, sort_order, enabled, created_at)"
        " VALUES (?, ?, 0, 1, ?)",
        (platform, name, now),
    )
    return int(cursor.lastrowid or 0)


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", value.lower()).strip("_")


async def _unique_service_code(
    conn: aiosqlite.Connection, provider_code: str, upstream_id: str
) -> str:
    base = _slug(f"{provider_code}_{upstream_id}") or _slug(provider_code) or "service"
    candidate = base[:64]
    suffix = 2
    while True:
        async with conn.execute(
            "SELECT 1 FROM services WHERE code = ?", (candidate,)
        ) as cur:
            if await cur.fetchone() is None:
                return candidate
        candidate = f"{base[:58]}_{suffix}"
        suffix += 1


async def _next_public_id(conn: aiosqlite.Connection) -> int:
    async with conn.execute(
        "SELECT MAX(public_id) AS current FROM services"
    ) as cur:
        row = await cur.fetchone()
    return int(row["current"] or 1000) + 1
