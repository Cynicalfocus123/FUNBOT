"""Manual (operator) fulfilment adapter.

Orders routed here move to ``awaiting`` and are completed through the admin
endpoint once an operator has delivered them. This is the sane default for a
panel that has not yet connected a fulfilment provider.
"""

from __future__ import annotations

from ..models import Order, Service
from .base import DeliveryResult, ProviderAdapter


class ManualAdapter(ProviderAdapter):
    code = "manual"
    name = "Manual / operator fulfilment"

    async def deliver(self, order: Order, service: Service) -> DeliveryResult:
        if order.quantity == 0:
            return DeliveryResult.ok(
                provider_ref=f"test-{order.public_id[:10]}",
                message="free test delivery (quantity 0)",
            )
        return DeliveryResult.ok(
            provider_ref=f"manual-{order.public_id[:10]}",
            message=f"queued for operator fulfilment of {service.code}",
            deferred=True,
        )
