"""Domain models and the shared vocabulary used across every module.

Enumerations are ``str`` subclasses so they serialise cleanly to JSON and land
in SQLite as plain text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping

from pydantic import BaseModel, Field, field_validator


class Platform(str, Enum):
    INSTAGRAM = "instagram"
    TIKTOK = "tiktok"
    YOUTUBE = "youtube"
    TWITTER = "twitter"
    FACEBOOK = "facebook"


class TargetKind(str, Enum):
    """What a submitted link points at."""

    PROFILE = "profile"
    POST = "post"
    VIDEO = "video"
    CHANNEL = "channel"
    GROUP = "group"
    GROUP_POST = "group_post"
    STORY = "story"
    PLAYLIST = "playlist"


class OrderStatus(str, Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    AWAITING = "awaiting"          # handed to an external provider, no result yet
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    DEAD_LETTER = "dead_letter"    # exhausted retries, needs a human


class EventKind(str, Enum):
    CREATED = "created"
    CLAIMED = "claimed"
    ATTEMPT_FAILED = "attempt_failed"
    RETRY_SCHEDULED = "retry_scheduled"
    PROVIDER_ACCEPTED = "provider_accepted"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    LEASE_EXPIRED = "lease_expired"
    MANUAL_NOTE = "manual_note"


@dataclass(slots=True)
class ResolvedTarget:
    """Canonical description of a submitted link.

    ``platform_id`` is the only field the delivery layer should rely on:
    a username, a post id, a video id or a channel id, normalised for the
    platform. ``canonical_url`` is a stable, shareable form of the link.
    """

    platform: Platform
    kind: TargetKind
    platform_id: str
    canonical_url: str
    raw_url: str
    username: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform.value,
            "kind": self.kind.value,
            "platform_id": self.platform_id,
            "canonical_url": self.canonical_url,
            "raw_url": self.raw_url,
            "username": self.username,
            "extra": self.extra,
        }


@dataclass(slots=True)
class Service:
    """A sellable line item from the catalog."""

    code: str
    platform: Platform
    target_kind: TargetKind
    name: str
    description: str
    min_quantity: int
    max_quantity: int
    price_per_1000_cents: int
    provider_code: str
    enabled: bool = True

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "Service":
        return cls(
            code=row["code"],
            platform=Platform(row["platform"]),
            target_kind=TargetKind(row["target_kind"]),
            name=row["name"],
            description=row["description"] or "",
            min_quantity=row["min_quantity"],
            max_quantity=row["max_quantity"],
            price_per_1000_cents=row["price_per_1000_cents"],
            provider_code=row["provider_code"],
            enabled=bool(row["enabled"]),
        )


@dataclass(slots=True)
class Order:
    """A queued unit of work.

    Mirrors the ``orders`` table one-to-one; ``from_row`` keeps the mapping in
    exactly one place so schema drift shows up as a test failure.
    """

    id: int
    public_id: str
    platform: Platform
    service_code: str
    target_input: str
    target_url: str
    target_id: str
    target_kind: TargetKind
    quantity: int
    status: OrderStatus
    priority: int
    attempts: int
    max_attempts: int
    next_attempt_at: str
    locked_by: str | None
    lease_expires_at: str | None
    provider_ref: str | None
    last_error: str | None
    external_ref: str | None
    created_at: str
    updated_at: str
    completed_at: str | None

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "Order":
        return cls(
            id=row["id"],
            public_id=row["public_id"],
            platform=Platform(row["platform"]),
            service_code=row["service_code"],
            target_input=row["target_input"],
            target_url=row["target_url"],
            target_id=row["target_id"],
            target_kind=TargetKind(row["target_kind"]),
            quantity=row["quantity"],
            status=OrderStatus(row["status"]),
            priority=row["priority"],
            attempts=row["attempts"],
            max_attempts=row["max_attempts"],
            next_attempt_at=row["next_attempt_at"],
            locked_by=row["locked_by"],
            lease_expires_at=row["lease_expires_at"],
            provider_ref=row["provider_ref"],
            last_error=row["last_error"],
            external_ref=row["external_ref"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
        )


# --------------------------------------------------------------------------- #
# API schemas
# --------------------------------------------------------------------------- #


class OrderCreate(BaseModel):
    """Body of ``POST /orders``."""

    service_code: str = Field(min_length=1, max_length=64)
    target: str = Field(min_length=3, max_length=2048, description="Profile, post or video link")
    quantity: int = Field(ge=1, le=1_000_000)
    external_ref: str | None = Field(default=None, max_length=128)

    @field_validator("target")
    @classmethod
    def _strip_target(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("target must not be blank")
        return value


class OrderView(BaseModel):
    """Public representation of an order (no internal locking fields)."""

    id: str
    platform: str
    service_code: str
    target: str
    target_id: str
    target_kind: str
    quantity: int
    status: str
    attempts: int
    provider_ref: str | None
    last_error: str | None
    external_ref: str | None
    created_at: str
    updated_at: str
    completed_at: str | None

    @classmethod
    def from_order(cls, order: Order) -> "OrderView":
        return cls(
            id=order.public_id,
            platform=order.platform.value,
            service_code=order.service_code,
            target=order.target_url,
            target_id=order.target_id,
            target_kind=order.target_kind.value,
            quantity=order.quantity,
            status=order.status.value,
            attempts=order.attempts,
            provider_ref=order.provider_ref,
            last_error=order.last_error,
            external_ref=order.external_ref,
            created_at=order.created_at,
            updated_at=order.updated_at,
            completed_at=order.completed_at,
        )


class ServiceView(BaseModel):
    code: str
    platform: str
    target_kind: str
    name: str
    description: str
    min_quantity: int
    max_quantity: int
    price_per_1000_cents: int

    @classmethod
    def from_service(cls, service: Service) -> "ServiceView":
        return cls(
            code=service.code,
            platform=service.platform.value,
            target_kind=service.target_kind.value,
            name=service.name,
            description=service.description,
            min_quantity=service.min_quantity,
            max_quantity=service.max_quantity,
            price_per_1000_cents=service.price_per_1000_cents,
        )
