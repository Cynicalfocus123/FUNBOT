"""Domain models and the shared vocabulary used across every module.

Enumerations are ``str`` subclasses so they serialise cleanly to JSON and land
in SQLite as plain text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal, Mapping

from pydantic import BaseModel, Field, field_validator, model_validator


class Platform(str, Enum):
    INSTAGRAM = "instagram"
    TIKTOK = "tiktok"
    YOUTUBE = "youtube"
    TWITTER = "twitter"
    FACEBOOK = "facebook"
    SNAPCHAT = "snapchat"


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
    PARTIAL = "partial"            # some of the ordered quantity was delivered
    REFUNDED = "refunded"          # charge returned to the buyer's wallet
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
    PARTIAL = "partial"            # delivered part of the order, refunded the rest
    FAILED = "failed"
    CANCELLED = "cancelled"
    LEASE_EXPIRED = "lease_expired"
    MANUAL_NOTE = "manual_note"
    DRIP_RUN_STARTED = "drip_run_started"


class Role(str, Enum):
    CUSTOMER = "customer"
    RESELLER = "reseller"
    ADMIN = "admin"


class UserStatus(str, Enum):
    ACTIVE = "active"
    BANNED = "banned"


class WalletKind(str, Enum):
    DEPOSIT = "deposit"
    ORDER_CHARGE = "order_charge"
    REFUND = "refund"
    ADMIN_CREDIT = "admin_credit"
    ADMIN_DEBIT = "admin_debit"
    REFERRAL_COMMISSION = "referral_commission"


class PaymentMethodKind(str, Enum):
    """How a deposit is settled.

    ``manual`` needs an operator to check the transfer; ``gateway`` is stored
    for a future payment-gateway adapter but can never be enabled until one is
    connected.
    """

    MANUAL = "manual"
    GATEWAY = "gateway"


class NotificationEvent(str, Enum):
    """Events that can be e-mailed to a customer or POSTed to a webhook."""

    ORDER_COMPLETED = "order.completed"
    ORDER_PARTIAL = "order.partial"
    ORDER_CANCELLED = "order.cancelled"
    ORDER_FAILED = "order.failed"
    TICKET_STAFF_REPLY = "ticket.staff_reply"
    DEPOSIT_APPROVED = "deposit.approved"
    DEPOSIT_REJECTED = "deposit.rejected"
    BALANCE_LOW = "balance.low"
    PROVIDER_LOW_BALANCE = "provider.low_balance"
    #: Task 13: an ``awaiting`` order has not moved for too long.
    ORDER_STUCK = "order.stuck"
    #: Task 11: the synchronous "test this webhook" button.
    WEBHOOK_TEST = "webhook.test"


class CommissionStatus(str, Enum):
    """Lifecycle of one referral commission."""

    HELD = "held"
    AVAILABLE = "available"
    PAID = "paid"
    REVERSED = "reversed"


class TicketCategory(str, Enum):
    """What a support ticket is about."""

    ORDER = "order"
    PAYMENT = "payment"
    REFILL = "refill"
    API = "api"
    ACCOUNT = "account"
    OTHER = "other"


class TicketPriority(str, Enum):
    """Triage level. Customers may never raise a ticket to ``urgent``."""

    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class TicketStatus(str, Enum):
    """Ticket lifecycle: staff and customer take turns on the pending states."""

    OPEN = "open"
    PENDING_CUSTOMER = "pending_customer"
    PENDING_STAFF = "pending_staff"
    RESOLVED = "resolved"
    CLOSED = "closed"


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
    public_id: int | None = None
    category_id: int | None = None
    tier: str | None = None
    cost_per_1000_cents: int = 0
    refill_days: int = 0
    start_time_text: str | None = None
    avg_time_minutes: int | None = None
    drip_feed_allowed: bool = False
    cancel_allowed: bool = True
    tags: str | None = None
    sort_order: int = 0
    provider_service_id: str | None = None
    fallback_provider_code: str | None = None
    fallback_provider_service_id: str | None = None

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
            public_id=row["public_id"],
            category_id=row["category_id"],
            tier=row["tier"],
            cost_per_1000_cents=row["cost_per_1000_cents"],
            refill_days=row["refill_days"],
            start_time_text=row["start_time_text"],
            avg_time_minutes=row["avg_time_minutes"],
            drip_feed_allowed=bool(row["drip_feed_allowed"]),
            cancel_allowed=bool(row["cancel_allowed"]),
            tags=row["tags"],
            sort_order=row["sort_order"],
            provider_service_id=row["provider_service_id"],
            fallback_provider_code=row["fallback_provider_code"],
            fallback_provider_service_id=row["fallback_provider_service_id"],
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
    user_id: int | None
    charge_cents: int
    refunded_cents: int
    delivered_quantity: int | None
    cost_cents: int
    drip_runs: int | None
    drip_interval_minutes: int | None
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
            user_id=row["user_id"],
            charge_cents=row["charge_cents"],
            refunded_cents=row["refunded_cents"],
            delivered_quantity=row["delivered_quantity"],
            cost_cents=row["cost_cents"],
            drip_runs=row["drip_runs"],
            drip_interval_minutes=row["drip_interval_minutes"],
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


@dataclass(slots=True)
class User:
    """A panel account.

    ``password_hash`` is intentionally absent: it stays inside the persistence
    layer so it cannot leak through an API response built from this dataclass.
    """

    id: int
    public_id: str
    username: str
    email: str
    role: Role
    status: UserStatus
    balance_cents: int
    referral_code: str | None
    referred_by: int | None
    created_at: str
    updated_at: str
    last_login_at: str | None

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "User":
        return cls(
            id=row["id"],
            public_id=row["public_id"],
            username=row["username"],
            email=row["email"],
            role=Role(row["role"]),
            status=UserStatus(row["status"]),
            balance_cents=row["balance_cents"],
            referral_code=row["referral_code"],
            referred_by=row["referred_by"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            last_login_at=row["last_login_at"],
        )


@dataclass(slots=True)
class WalletTransaction:
    """One immutable journal entry for a wallet balance change.

    ``amount_cents`` is signed: positive is money in, negative is money out.
    """

    id: int
    user_id: int
    kind: WalletKind
    amount_cents: int
    balance_after_cents: int
    order_id: int | None
    note: str | None
    created_by: int | None
    created_at: str

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "WalletTransaction":
        return cls(
            id=row["id"],
            user_id=row["user_id"],
            kind=WalletKind(row["kind"]),
            amount_cents=row["amount_cents"],
            balance_after_cents=row["balance_after_cents"],
            order_id=row["order_id"],
            note=row["note"],
            created_by=row["created_by"],
            created_at=row["created_at"],
        )


# --------------------------------------------------------------------------- #
# API schemas
# --------------------------------------------------------------------------- #


class DripFeed(BaseModel):
    """Optional drip-feed schedule for an order."""

    runs: int = Field(ge=2, le=100)
    #: Omitted means "use ``Settings.drip_feed_default_minutes``".
    interval_minutes: int | None = Field(default=None, ge=5, le=1440)


class OrderCreate(BaseModel):
    """Body of ``POST /orders``."""

    service_code: str = Field(min_length=1, max_length=64)
    target: str = Field(min_length=3, max_length=2048, description="Profile, post or video link")
    # 0 = free test order (SMM_TEST_MODE)
    quantity: int = Field(ge=0, le=1_000_000)
    external_ref: str | None = Field(default=None, max_length=128)
    drip_feed: DripFeed | None = None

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
    charge_cents: int
    refunded_cents: int
    delivered_quantity: int | None
    drip_runs: int | None
    drip_interval_minutes: int | None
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
            charge_cents=order.charge_cents,
            refunded_cents=order.refunded_cents,
            delivered_quantity=order.delivered_quantity,
            drip_runs=order.drip_runs,
            drip_interval_minutes=order.drip_interval_minutes,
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


# --------------------------------------------------------------------------- #
# Auth schemas
# --------------------------------------------------------------------------- #

_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class SignupRequest(BaseModel):
    """Body of ``POST /auth/signup``."""

    username: str = Field(min_length=3, max_length=20, pattern=r"^[A-Za-z0-9_]+$")
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8)
    accept_terms: bool
    referral_code: str | None = Field(default=None, max_length=32)

    @field_validator("username", "email", mode="before")
    @classmethod
    def _strip(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator("referral_code", mode="before")
    @classmethod
    def _clean_referral_code(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value

    @field_validator("email")
    @classmethod
    def _valid_email(cls, value: str) -> str:
        if not _EMAIL_PATTERN.match(value):
            raise ValueError("invalid email address")
        return value

    @field_validator("accept_terms")
    @classmethod
    def _terms_accepted(cls, value: bool) -> bool:
        if not value:
            raise ValueError("you must accept the terms of service")
        return value


class LoginRequest(BaseModel):
    """Body of ``POST /auth/login``."""

    identity: str = Field(min_length=1, max_length=254, description="Username or email")
    password: str = Field(min_length=1)

    @field_validator("identity", mode="before")
    @classmethod
    def _strip(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class UserView(BaseModel):
    """Public representation of a user (``password_hash`` is never included)."""

    id: str
    username: str
    email: str
    role: str
    status: str
    balance_cents: int
    referral_code: str | None
    created_at: str
    last_login_at: str | None

    @classmethod
    def from_user(cls, user: User) -> "UserView":
        return cls(
            id=user.public_id,
            username=user.username,
            email=user.email,
            role=user.role.value,
            status=user.status.value,
            balance_cents=user.balance_cents,
            referral_code=user.referral_code,
            created_at=user.created_at,
            last_login_at=user.last_login_at,
        )


class AuthResponse(BaseModel):
    """Signup/login payload: the user plus the raw session token."""

    user: UserView
    token: str


# --------------------------------------------------------------------------- #
# Customer (/me) schemas
# --------------------------------------------------------------------------- #


class WalletTransactionView(BaseModel):
    """One wallet journal row as shown to its owner."""

    id: int
    kind: str
    amount_cents: int
    balance_after_cents: int
    order_id: int | None
    note: str | None
    created_at: str

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "WalletTransactionView":
        return cls(
            id=row["id"],
            kind=row["kind"],
            amount_cents=row["amount_cents"],
            balance_after_cents=row["balance_after_cents"],
            order_id=row["order_id"],
            note=row["note"],
            created_at=row["created_at"],
        )


class WalletPage(BaseModel):
    """``GET /me/wallet``: current balance plus the most recent journal rows."""

    balance_cents: int
    transactions: list[WalletTransactionView]


class DepositCreate(BaseModel):
    """Body of ``POST /me/deposits``.

    ``method_code`` is optional so older clients that only send a free-text
    ``method`` keep working. When it is given, the server resolves the method
    row and stores its name in ``method``.
    """

    amount_cents: int = Field(ge=1)
    method: str | None = Field(default=None, max_length=64)
    method_code: str | None = Field(default=None, max_length=64)
    reference: str | None = Field(default=None, max_length=128)

    @field_validator("method", "method_code", mode="before")
    @classmethod
    def _strip_method(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip() or None
        return value

    @model_validator(mode="after")
    def _method_required(self) -> "DepositCreate":
        if not self.method_code and not self.method:
            raise ValueError("method or method_code is required")
        return self


class DepositView(BaseModel):
    """A deposit request as shown to its owner (no balance impact until approved)."""

    id: int
    public_id: str | None
    amount_cents: int
    method: str
    method_code: str | None
    reference: str | None
    bonus_cents: int
    status: str
    created_at: str
    decided_at: str | None
    note: str | None

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "DepositView":
        return cls(
            id=row["id"],
            public_id=row["public_id"],
            amount_cents=row["amount_cents"],
            method=row["method"],
            method_code=row["method_code"],
            reference=row["reference"],
            bonus_cents=row["bonus_cents"],
            status=row["status"],
            created_at=row["created_at"],
            decided_at=row["decided_at"],
            note=row["note"],
        )


class PaymentMethodView(BaseModel):
    """An enabled payment method as offered to customers."""

    code: str
    name: str
    description: str | None
    icon: str | None
    kind: str
    min_cents: int
    bonus_bps: int
    instructions: str | None

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "PaymentMethodView":
        return cls(
            code=row["code"],
            name=row["name"],
            description=row["description"],
            icon=row["icon"],
            kind=row["kind"],
            min_cents=row["min_cents"],
            bonus_bps=row["bonus_bps"],
            instructions=row["instructions"],
        )


class OrdersPage(BaseModel):
    """``GET /me/orders``: one page of orders plus per-tab counts."""

    orders: list[OrderView]
    counts: dict[str, int]


class RefillView(BaseModel):
    """A refill request as shown to its owner."""

    id: int
    order_id: str
    status: str
    created_at: str
    decided_at: str | None
    note: str | None

    @classmethod
    def from_row(cls, row: Mapping[str, Any], order_public_id: str) -> "RefillView":
        return cls(
            id=row["id"],
            order_id=order_public_id,
            status=row["status"],
            created_at=row["created_at"],
            decided_at=row["decided_at"],
            note=row["note"],
        )


# --------------------------------------------------------------------------- #
# Admin (/admin) request schemas
# --------------------------------------------------------------------------- #
def _strip_text(value: Any) -> Any:
    """Shared ``mode="before"`` cleaner: trim strings, leave other types alone."""
    return value.strip() if isinstance(value, str) else value


class BanUserRequest(BaseModel):
    """Body of ``POST /admin/users/{public_id}/ban``."""

    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason", mode="before")
    @classmethod
    def _clean_reason(cls, value: Any) -> Any:
        return _strip_text(value)


class RoleUpdateRequest(BaseModel):
    """Body of ``POST /admin/users/{public_id}/role``."""

    role: Role


class BalanceAdjustRequest(BaseModel):
    """Body of ``POST /admin/users/{public_id}/balance``.

    ``amount_cents`` is signed: positive credits, negative debits. Money stays
    integer cents, and the operator must explain the movement.
    """

    amount_cents: int
    note: str = Field(min_length=3, max_length=500)

    @field_validator("note", mode="before")
    @classmethod
    def _clean_note(cls, value: Any) -> Any:
        return _strip_text(value)

    @field_validator("amount_cents")
    @classmethod
    def _non_zero(cls, value: int) -> int:
        if value == 0:
            raise ValueError("amount_cents must be a non-zero amount")
        return value


class NoteRequest(BaseModel):
    """A mandatory operator note (deposit and refill rejections)."""

    note: str = Field(min_length=3, max_length=500)

    @field_validator("note", mode="before")
    @classmethod
    def _clean_note(cls, value: Any) -> Any:
        return _strip_text(value)


class PaymentMethodCreateRequest(BaseModel):
    """Body of ``POST /admin/payment-methods``.

    A ``gateway`` method may be saved, but never enabled: there is no gateway
    adapter yet, so the route refuses that combination with a 409.
    """

    code: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    icon: str | None = Field(default=None, max_length=100)
    kind: PaymentMethodKind
    min_cents: int = Field(ge=1)
    bonus_bps: int = Field(default=0, ge=0, le=2000)
    instructions: str | None = Field(default=None, max_length=4000)
    enabled: bool = False
    sort_order: int = 0

    @field_validator("code", "name", "description", "icon", "instructions",
                     mode="before")
    @classmethod
    def _clean_text(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value


class PaymentMethodPatchRequest(BaseModel):
    """Body of ``PATCH /admin/payment-methods/{code}``: every editable field.

    Only the fields actually sent are applied. Enabling a ``gateway`` method is
    rejected with a 409 by the route.
    """

    code: str | None = Field(default=None, min_length=1, max_length=64,
                             pattern=r"^[a-z0-9_]+$")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    icon: str | None = Field(default=None, max_length=100)
    kind: PaymentMethodKind | None = None
    min_cents: int | None = Field(default=None, ge=1)
    bonus_bps: int | None = Field(default=None, ge=0, le=2000)
    instructions: str | None = Field(default=None, max_length=4000)
    enabled: bool | None = None
    sort_order: int | None = None

    @field_validator("code", "name", "description", "icon", "instructions",
                     mode="before")
    @classmethod
    def _clean_text(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value


class ServiceCreateRequest(BaseModel):
    """Body of ``POST /admin/services``."""

    code: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")
    platform: Platform
    target_kind: TargetKind
    action: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    min_quantity: int = Field(default=1, ge=1)
    max_quantity: int = Field(default=1_000_000, ge=1)
    price_per_1000_cents: int = Field(default=0, ge=0)
    cost_per_1000_cents: int = Field(default=0, ge=0)
    provider_code: str = Field(default="manual", min_length=1, max_length=64)
    enabled: bool = True
    provider_service_id: str | None = Field(default=None, max_length=128)
    fallback_provider_code: str | None = Field(default=None, max_length=64)
    fallback_provider_service_id: str | None = Field(default=None, max_length=128)
    category_id: int | None = None
    tier: str | None = Field(default=None, max_length=32)
    refill_days: int = Field(default=0, ge=0, le=3650)
    start_time_text: str | None = Field(default=None, max_length=64)
    avg_time_minutes: int | None = Field(default=None, ge=0)
    drip_feed_allowed: bool = False
    cancel_allowed: bool = True
    tags: str | None = Field(default=None, max_length=500)
    sort_order: int = 0
    public_id: int | None = Field(
        default=None, ge=1, description="Customer-facing number; auto-assigned if omitted"
    )

    @model_validator(mode="after")
    def _quantity_bounds(self) -> "ServiceCreateRequest":
        if self.max_quantity < self.min_quantity:
            raise ValueError("max_quantity must be greater than or equal to min_quantity")
        return self


class ServicePatchRequest(BaseModel):
    """Body of ``PATCH /admin/services/{code}``: every editable catalog field.

    Only the fields the operator actually sent are applied (``model_fields_set``),
    so an omitted field is left untouched while an explicit ``null`` clears it.
    """

    platform: Platform | None = None
    target_kind: TargetKind | None = None
    action: str | None = Field(default=None, min_length=1, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    min_quantity: int | None = Field(default=None, ge=1)
    max_quantity: int | None = Field(default=None, ge=1)
    price_per_1000_cents: int | None = Field(default=None, ge=0)
    cost_per_1000_cents: int | None = Field(default=None, ge=0)
    provider_code: str | None = Field(default=None, min_length=1, max_length=64)
    enabled: bool | None = None
    provider_service_id: str | None = Field(default=None, max_length=128)
    fallback_provider_code: str | None = Field(default=None, max_length=64)
    fallback_provider_service_id: str | None = Field(default=None, max_length=128)
    category_id: int | None = None
    tier: str | None = Field(default=None, max_length=32)
    refill_days: int | None = Field(default=None, ge=0, le=3650)
    start_time_text: str | None = Field(default=None, max_length=64)
    avg_time_minutes: int | None = Field(default=None, ge=0)
    drip_feed_allowed: bool | None = None
    cancel_allowed: bool | None = None
    tags: str | None = Field(default=None, max_length=500)
    sort_order: int | None = None
    public_id: int | None = Field(default=None, ge=1)


class BulkServiceRequest(BaseModel):
    """Body of ``POST /admin/services/bulk``. There is no bulk delete."""

    codes: list[str] = Field(min_length=1, max_length=500)
    action: Literal["enable", "disable", "set_markup"]
    markup_bps: int | None = Field(default=None, ge=0, le=100_000)

    @model_validator(mode="after")
    def _markup_required(self) -> "BulkServiceRequest":
        if self.action == "set_markup" and self.markup_bps is None:
            raise ValueError("markup_bps is required when action is set_markup")
        return self


class CategoryCreateRequest(BaseModel):
    """Body of ``POST /admin/categories``."""

    platform: Platform
    name: str = Field(min_length=1, max_length=100)
    sort_order: int = 0
    enabled: bool = True

    @field_validator("name", mode="before")
    @classmethod
    def _clean_name(cls, value: Any) -> Any:
        return _strip_text(value)


class CategoryPatchRequest(BaseModel):
    """Body of ``PATCH /admin/categories/{id}``."""

    platform: Platform | None = None
    name: str | None = Field(default=None, min_length=1, max_length=100)
    sort_order: int | None = None
    enabled: bool | None = None


class PriceRuleCreateRequest(BaseModel):
    """Body of ``POST /admin/price-rules``."""

    service_code: str | None = Field(default=None, max_length=64)
    role: Role | None = None
    min_quantity: int = Field(default=0, ge=0)
    discount_bps: int = Field(ge=0, le=9000)
    enabled: bool = True


class PriceRulePatchRequest(BaseModel):
    """Body of ``PATCH /admin/price-rules/{id}`` (edit or enable/disable)."""

    service_code: str | None = Field(default=None, max_length=64)
    role: Role | None = None
    min_quantity: int | None = Field(default=None, ge=0)
    discount_bps: int | None = Field(default=None, ge=0, le=9000)
    enabled: bool | None = None


class OrderPartialRequest(BaseModel):
    """Body of ``POST /admin/orders/{public_id}/partial``."""

    delivered_quantity: int = Field(ge=0)


# --------------------------------------------------------------------------- #
# Support ticket request schemas (task 08)
# --------------------------------------------------------------------------- #
class TicketCreateRequest(BaseModel):
    """Body of ``POST /me/tickets``.

    There is no way for a customer to open an ``urgent`` ticket: ``urgent`` is
    rejected here and reserved for staff triage.
    """

    subject: str = Field(min_length=3, max_length=120)
    category: TicketCategory
    body: str = Field(min_length=5, max_length=5000)
    order_public_id: str | None = Field(default=None, max_length=64)
    priority: TicketPriority | None = None

    @field_validator("subject", "body", mode="before")
    @classmethod
    def _clean_text(cls, value: Any) -> Any:
        return _strip_text(value)

    @field_validator("order_public_id", mode="before")
    @classmethod
    def _clean_order(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip() or None
        return value

    @field_validator("priority")
    @classmethod
    def _no_urgent(cls, value: TicketPriority | None) -> TicketPriority | None:
        if value is TicketPriority.URGENT:
            raise ValueError("customers cannot set the urgent priority")
        return value


class TicketPatchRequest(BaseModel):
    """Body of ``PATCH /admin/tickets/{public_id}``.

    ``assigned_to`` is an admin ``public_id``; ``null`` or an empty string
    unassigns the ticket.
    """

    status: TicketStatus | None = None
    priority: TicketPriority | None = None
    assigned_to: str | None = Field(default=None, max_length=64)


class CannedResponseCreateRequest(BaseModel):
    """Body of ``POST /admin/canned-responses``."""

    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=5000)
    enabled: bool = True

    @field_validator("title", mode="before")
    @classmethod
    def _clean_title(cls, value: Any) -> Any:
        return _strip_text(value)


class CannedResponsePatchRequest(BaseModel):
    """Body of ``PATCH /admin/canned-responses/{id}`` (no delete)."""

    title: str | None = Field(default=None, min_length=1, max_length=120)
    body: str | None = Field(default=None, min_length=1, max_length=5000)
    enabled: bool | None = None


# --------------------------------------------------------------------------- #
# API key request schemas (task 10)
# --------------------------------------------------------------------------- #
class ApiKeyCreateRequest(BaseModel):
    """Body of ``POST /me/api-keys``. The key itself is generated server-side."""

    name: str = Field(min_length=1, max_length=100)

    @field_validator("name", mode="before")
    @classmethod
    def _clean_name(cls, value: Any) -> Any:
        return _strip_text(value)


# --------------------------------------------------------------------------- #
# Notification request schemas (task 11)
# --------------------------------------------------------------------------- #
class NotificationPrefsUpdate(BaseModel):
    """Body of ``PUT /me/notification-prefs``.

    Only the fields present in the request are changed; an omitted flag keeps
    its current value. All three default to enabled for a new account.
    """

    email_order_updates: bool | None = None
    email_ticket_replies: bool | None = None
    email_low_balance: bool | None = None


class WebhookCreateRequest(BaseModel):
    """Body of ``POST /me/webhooks``."""

    url: str = Field(min_length=8, max_length=2048)
    events: list[str] = Field(min_length=1, max_length=32)

    @field_validator("url", mode="before")
    @classmethod
    def _clean_url(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("events")
    @classmethod
    def _known_events(cls, value: list[str]) -> list[str]:
        known = {event.value for event in NotificationEvent}
        cleaned: list[str] = []
        for item in value:
            name = item.strip()
            if not name:
                continue
            if name not in known:
                raise ValueError(f"unknown notification event: {name}")
            if name not in cleaned:
                cleaned.append(name)
        if not cleaned:
            raise ValueError("at least one notification event is required")
        return cleaned
