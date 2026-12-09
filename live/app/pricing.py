"""Pricing engine: role pricing, bulk discounts and the cost floor.

The quote is pure integer arithmetic. ``rules`` are the rows of
``price_rules``; the engine picks the single most specific enabled match:

1. a rule naming the service beats an all-services rule,
2. a rule naming the role beats an all-roles rule,
3. the highest ``min_quantity`` that is ``<= quantity`` wins,
4. the newest rule breaks a remaining tie.

A discount may never push the charge below what the provider costs us; if it
would, the discount is capped and a warning is logged.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from .models import Role, Service
from .wallet import ceil_div

log = logging.getLogger("panel.pricing")


@dataclass(frozen=True, slots=True)
class Quote:
    """What a customer pays for ``quantity`` units of one service."""

    unit_price_per_1000_cents: int
    discount_bps: int
    charge_cents: int
    cost_cents: int
    profit_cents: int


def _value(rule: Any, key: str, default: Any = None) -> Any:
    # sqlite3.Row supports ``rule[key]`` but is not registered as a Mapping,
    # so try item access first for both rows and plain dicts.
    try:
        return rule[key]
    except (KeyError, IndexError, TypeError):
        pass
    if isinstance(rule, Mapping):
        return rule.get(key, default)
    return getattr(rule, key, default)


def _role_value(user_role: Role | str | None) -> str | None:
    if user_role is None:
        return None
    if isinstance(user_role, Role):
        return user_role.value
    return str(user_role)


def _best_rule(
    service: Service,
    quantity: int,
    user_role: Role | str | None,
    rules: Iterable[Any],
) -> Any | None:
    role_value = _role_value(user_role)
    best: Any | None = None
    best_key: tuple[int, int, int, int] | None = None
    for rule in rules:
        if not bool(_value(rule, "enabled", 1)):
            continue
        rule_service = _value(rule, "service_code")
        if rule_service is not None and rule_service != service.code:
            continue
        rule_role = _value(rule, "role")
        if rule_role is not None and rule_role != role_value:
            continue
        min_quantity = int(_value(rule, "min_quantity", 0) or 0)
        if min_quantity > quantity:
            continue
        key = (
            1 if rule_service is not None else 0,
            1 if rule_role is not None else 0,
            min_quantity,
            int(_value(rule, "id", 0) or 0),
        )
        if best_key is None or key > best_key:
            best, best_key = rule, key
    return best


def quote(
    service: Service,
    quantity: int,
    user_role: Role | str | None,
    *,
    rules: Iterable[Any] = (),
) -> Quote:
    """Price ``quantity`` units of ``service`` for a user role."""
    quantity = max(0, int(quantity))
    base_price = max(0, int(service.price_per_1000_cents))
    cost_unit = max(0, int(service.cost_per_1000_cents))
    cost_cents = ceil_div(cost_unit * quantity, 1000)

    rule = _best_rule(service, quantity, user_role, rules)
    discount_bps = int(_value(rule, "discount_bps", 0) or 0) if rule is not None else 0
    discount_bps = max(0, min(discount_bps, 9000))

    unit_price = base_price * (10000 - discount_bps) // 10000
    charge_cents = ceil_div(unit_price * quantity, 1000)

    if charge_cents < cost_cents:
        # Cap the discount so the sale still covers the provider cost.
        if base_price > 0:
            max_discount = max(
                0, (base_price - cost_unit) * 10000 // base_price
            )
        else:
            max_discount = 0
        capped = min(discount_bps, max_discount)
        if capped != discount_bps:
            log.warning(
                "pricing discount capped at cost for %s: requested %s bps, capped to %s bps",
                service.code,
                discount_bps,
                capped,
            )
        discount_bps = capped
        unit_price = base_price * (10000 - discount_bps) // 10000
        charge_cents = ceil_div(unit_price * quantity, 1000)

    if charge_cents < cost_cents:
        # Misconfigured catalog (cost above price): never sell below cost.
        log.warning(
            "pricing for %s is below cost (%s < %s); charging cost",
            service.code,
            charge_cents,
            cost_cents,
        )
        charge_cents = cost_cents

    return Quote(
        unit_price_per_1000_cents=unit_price,
        discount_bps=discount_bps,
        charge_cents=charge_cents,
        cost_cents=cost_cents,
        profit_cents=charge_cents - cost_cents,
    )
