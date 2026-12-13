"""Schemas for the API dashboard (``/api-section``).

The bodies and responses of the customer-facing API section live here so
``app/apikeys/dashboard.py`` stays a thin routing layer. Key management reuses
the exact same rules as ``POST /me/api-keys`` (see ``app/apikeys/routes.py``);
this module only describes the slightly richer payloads the dashboard shows
(adds usage counters and a derived ``status``).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from ..models import ApiKeyCreateRequest

KeyStatus = Literal["active", "revoked"]


class ApiKeyNameRequest(ApiKeyCreateRequest):
    """Body of ``POST /api-section/keys/generate``.

    Same validation as ``POST /me/api-keys`` (trimmed name, 1-100 characters);
    the only difference is which router serves it.
    """


class ApiKeySummary(BaseModel):
    """One key as shown in the API section: never contains the secret."""

    id: int
    name: str | None = None
    prefix: str
    status: KeyStatus
    created_at: str
    last_used_at: str | None = None
    orders_count: int = Field(ge=0)
    spend_cents: int


class ApiKeyCreated(ApiKeySummary):
    """The one-time answer of key generation: the only response with ``key``."""

    key: str


class KeyTestRequest(BaseModel):
    """Body of ``POST /api-section/test`` — the key the customer pasted."""

    key: str = Field(min_length=8, max_length=256)


class KeyTestResult(BaseModel):
    """Result of a connection test. A failure is ``ok: false`` with ``error``.

    The full key is never echoed back; ``key_prefix`` only identifies which key
    was tested.
    """

    ok: bool
    error: str | None = None
    balance: str | None = None
    currency: str | None = None
    key_prefix: str | None = None


class ActionParameter(BaseModel):
    """One parameter of a ``POST /api/v2`` action."""

    name: str
    required: bool
    description: str


class ActionDoc(BaseModel):
    """Documentation of one action of the reseller API."""

    action: str
    description: str
    parameters: list[ActionParameter]
    example_request: dict[str, Any]
    example_response: Any


class ApiDocsResponse(BaseModel):
    """Everything a customer needs to call ``POST /api/v2`` for each action."""

    method: str
    url: str
    content_types: list[str]
    authentication: str
    currency: str
    actions: list[ActionDoc]
