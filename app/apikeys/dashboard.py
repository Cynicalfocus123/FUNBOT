"""API dashboard: ``/api-section`` for logged-in customers.

This router is the "API" page's backend: it manages the caller's own reseller
keys (reusing the exact creation/revocation rules of ``/me/api-keys``), documents
``POST /api/v2`` from the action registry in :mod:`app.apikeys.reseller`, and can
validate a pasted key with a live balance check.

Every route is scoped to the logged-in user: another user's key is a ``404``.
``/api-section/*`` is rate limited per user with ``SMM_RATE_PUBLIC_PER_MIN`` and
the connection test also spends a token from the tested key's API quota
(``SMM_RATE_API_PER_MIN``), which is the same bucket ``POST /api/v2`` uses.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from ..auth.deps import get_current_user
from ..db import Database
from ..models import User
from ..ratelimit import RateLimiter
from ..util import cents_to_decimal
from .keys import hash_key
from .models import (
    ActionDoc,
    ActionParameter,
    ApiDocsResponse,
    ApiKeyCreated,
    ApiKeyNameRequest,
    ApiKeySummary,
    KeyTestRequest,
    KeyTestResult,
)
from .reseller import ACTION_HANDLERS, CURRENCY
from .routes import issue_key as _issue_key, revoke_key as _revoke_key

router = APIRouter(prefix="/api-section", tags=["api-section"])


# --------------------------------------------------------------------------- #
# Rate limiting: per user, with the existing token-bucket limiter.
# --------------------------------------------------------------------------- #
async def api_section_user(
    request: Request,
    user: User = Depends(get_current_user),
) -> User:
    """The logged-in user, after spending one ``/api-section/*`` token."""
    settings = request.app.state.settings
    limiter: RateLimiter = request.app.state.ratelimit
    allowed, retry_after = limiter.hit(
        f"api-section:{user.id}", per_min=settings.rate_public_per_min
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="rate limit exceeded",
            headers={"Retry-After": str(retry_after)},
        )
    return user


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


# --------------------------------------------------------------------------- #
# Key listing with usage counters
# --------------------------------------------------------------------------- #
_KEY_SUMMARY_SQL = """
SELECT k.id           AS id,
       k.name         AS name,
       k.prefix       AS prefix,
       k.created_at   AS created_at,
       k.last_used_at AS last_used_at,
       k.revoked_at   AS revoked_at,
       COUNT(o.id)    AS orders_count,
       COALESCE(SUM(o.charge_cents - o.refunded_cents), 0) AS spend_cents
  FROM api_keys k
  LEFT JOIN orders o ON o.api_key_id = k.id
 WHERE k.user_id = ?
 GROUP BY k.id
 ORDER BY k.id DESC
"""


def _summary(row: Any) -> dict[str, Any]:
    """One key row with its derived status and integer-cents usage."""
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "prefix": row["prefix"],
        "status": "active" if row["revoked_at"] is None else "revoked",
        "created_at": row["created_at"],
        "last_used_at": row["last_used_at"],
        "orders_count": int(row["orders_count"] or 0),
        "spend_cents": int(row["spend_cents"] or 0),
    }


async def _summaries(db: Database, user_id: int) -> list[dict[str, Any]]:
    rows = await db.fetchall(_KEY_SUMMARY_SQL, (user_id,))
    return [_summary(row) for row in rows]


# --------------------------------------------------------------------------- #
# Keys
# --------------------------------------------------------------------------- #
@router.post("/keys/generate", status_code=201, response_model=ApiKeyCreated)
async def generate_api_key(
    payload: ApiKeyNameRequest,
    request: Request,
    user: User = Depends(api_section_user),
) -> dict[str, Any]:
    """Create a key with the same rules as ``POST /me/api-keys``.

    The raw key is in the response exactly once; only its SHA-256 hash is
    stored.
    """
    result = await _issue_key(
        request.app.state.db, user, payload.name, ip=_client_ip(request)
    )
    summaries = await _summaries(request.app.state.db, user.id)
    created = next(item for item in summaries if item["id"] == int(result["id"]))
    created["key"] = result["key"]
    return created


@router.get("/keys", response_model=list[ApiKeySummary])
async def list_api_keys(
    request: Request,
    user: User = Depends(api_section_user),
) -> list[dict[str, Any]]:
    """The caller's keys with per-key order count and spend (never the secret)."""
    return await _summaries(request.app.state.db, user.id)


@router.post("/keys/{key_id}/revoke", response_model=list[ApiKeySummary])
async def revoke_api_key(
    key_id: int,
    request: Request,
    user: User = Depends(api_section_user),
) -> list[dict[str, Any]]:
    """Revoke one of the caller's keys and return the updated key list."""
    db: Database = request.app.state.db
    await _revoke_key(db, user, key_id, ip=_client_ip(request))
    return await _summaries(db, user.id)


# --------------------------------------------------------------------------- #
# Documentation, built from the real actions of the reseller API
# --------------------------------------------------------------------------- #
def _parameter(name: str, required: bool, description: str) -> ActionParameter:
    return ActionParameter(name=name, required=required, description=description)


#: Everything needed to call each ``POST /api/v2`` action. The docs endpoint
#: iterates :data:`app.apikeys.reseller.ACTION_HANDLERS`, so a new action must
#: be documented here too (``tests/test_api_dashboard.py`` enforces parity).
ACTION_DOCS: dict[str, dict[str, Any]] = {
    "services": {
        "description": (
            "List every enabled service with the rate your key is priced at, "
            "its minimum/maximum quantity and whether refill, cancel and drip "
            "feed are available."
        ),
        "parameters": [],
        "example_response": [
            {
                "service": 1001,
                "name": "Instagram Followers",
                "type": "Default",
                "category": "Followers",
                "rate": "1.20",
                "min": 100,
                "max": 100000,
                "refill": False,
                "cancel": True,
                "dripfeed": False,
            }
        ],
    },
    "add": {
        "description": (
            "Place an order. The amount is charged from your wallet at the "
            "rate listed by the services action; the order id is returned."
        ),
        "parameters": [
            _parameter("service", True, "Service id from the services action."),
            _parameter("link", True, "Public link to the post, profile or video."),
            _parameter("quantity", True, "How many units to deliver."),
            _parameter("runs", False, "Optional drip feed: number of runs."),
            _parameter(
                "interval", False, "Optional drip feed: minutes between runs."
            ),
        ],
        "example_response": {"order": "6f1d0c9e8a7b4c3d9e2f1a0b3c4d5e6f"},
    },
    "status": {
        "description": (
            "Read the status of one order (the order parameter) or many at "
            "once (orders as a comma-separated list)."
        ),
        "parameters": [
            _parameter("order", False, "One order id."),
            _parameter(
                "orders", False, "Comma-separated order ids for a batch answer."
            ),
        ],
        "example_response": {
            "charge": "1.20",
            "start_count": 0,
            "status": "In progress",
            "remains": 100,
            "currency": CURRENCY,
        },
    },
    "balance": {
        "description": "Your wallet balance. No further parameters are needed.",
        "parameters": [],
        "example_response": {"balance": "25.00", "currency": CURRENCY},
    },
    "refill": {
        "description": (
            "Request a refill for one of your completed orders that is still "
            "inside its refill window."
        ),
        "parameters": [_parameter("order", True, "Order id to refill.")],
        "example_response": {"refill": 17},
    },
    "cancel": {
        "description": (
            "Cancel one order (the order parameter) or several (orders). Only "
            "orders that have not started can be cancelled."
        ),
        "parameters": [
            _parameter("order", False, "One order id."),
            _parameter("orders", True, "Comma-separated order ids to cancel."),
        ],
        "example_response": {"cancel": {"6f1d0c9e8a7b4c3d9e2f1a0b3c4d5e6f": {"status": "canceled"}}},
    },
}


def _action_docs() -> list[ActionDoc]:
    """Build the docs list from the actions ``reseller.py`` actually handles."""
    actions: list[ActionDoc] = []
    for action in ACTION_HANDLERS:
        doc = ACTION_DOCS.get(action)
        if doc is None:
            # Never hide an action: a missing entry still shows up (and the
            # parity test makes sure that cannot stay unnoticed).
            doc = {"description": "", "parameters": [], "example_response": {}}
        example_request: dict[str, Any] = {
            "key": "smm_example_key",
            "action": action,
        }
        for parameter in doc["parameters"]:
            if not parameter.required:
                continue
            if parameter.name == "quantity":
                example_request[parameter.name] = 250
            elif parameter.name == "service":
                example_request[parameter.name] = 1001
            elif parameter.name == "link":
                example_request[parameter.name] = "https://www.instagram.com/some.user/"
            else:
                example_request[parameter.name] = "6f1d0c9e8a7b4c3d9e2f1a0b3c4d5e6f"
        actions.append(
            ActionDoc(
                action=action,
                description=doc["description"],
                parameters=[
                    _parameter("key", True, "Your API key (smm_...)."),
                    _parameter("action", True, f'Always "{action}" for this call.'),
                ]
                + list(doc["parameters"]),
                example_request=example_request,
                example_response=doc["example_response"],
            )
        )
    return actions


@router.get("/docs", response_model=ApiDocsResponse)
async def api_docs(
    request: Request,
    user: User = Depends(api_section_user),
) -> dict[str, Any]:
    """How to call ``POST /api/v2`` — generated from the live action list."""
    base = str(request.base_url).rstrip("/")
    return {
        "method": "POST",
        "url": base + "/api/v2",
        "content_types": [
            "application/json",
            "application/x-www-form-urlencoded",
        ],
        "authentication": (
            "Send your API key as the key parameter in the request body. "
            "Keys are shown once when created in this section."
        ),
        "currency": CURRENCY,
        "actions": _action_docs(),
    }


# --------------------------------------------------------------------------- #
# Connection test
# --------------------------------------------------------------------------- #
@router.post("/test", response_model=KeyTestResult, response_model_exclude_none=True)
async def test_api_key(
    payload: KeyTestRequest,
    request: Request,
    user: User = Depends(api_section_user),
) -> dict[str, Any]:
    """Validate a pasted key and report its balance.

    An invalid, revoked or foreign key answers ``200`` with ``ok: false`` so the
    page can show the reason. The full key is never echoed.
    """
    db: Database = request.app.state.db
    settings = request.app.state.settings
    limiter: RateLimiter = request.app.state.ratelimit

    row = await db.fetchone(
        "SELECT * FROM api_keys WHERE key_hash = ?", (hash_key(payload.key),)
    )
    if row is None:
        return {"ok": False, "error": "invalid API key"}
    if int(row["user_id"]) != user.id:
        return {"ok": False, "error": "API key belongs to another account"}
    if row["revoked_at"] is not None:
        return {"ok": False, "error": "API key is revoked"}

    # The same bucket POST /api/v2 uses, so testing spends the key's quota.
    allowed, retry_after = limiter.hit(
        f"apikey:{row['key_hash']}", per_min=settings.rate_api_per_min
    )
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="rate limit exceeded",
            headers={"Retry-After": str(retry_after)},
        )

    balance_row = await db.fetchone(
        "SELECT balance_cents FROM users WHERE id = ?", (user.id,)
    )
    balance = int(balance_row["balance_cents"]) if balance_row is not None else 0
    return {
        "ok": True,
        "balance": cents_to_decimal(balance),
        "currency": CURRENCY,
        "key_prefix": row["prefix"],
    }
