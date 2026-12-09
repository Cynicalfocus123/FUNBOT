"""Delivery errors shared by the email and webhook senders.

``PermanentDeliveryError`` tells the outbox not to retry (a missing SMTP relay
or a webhook URL that resolves to a private address will not fix itself);
``DeliveryError`` is transient and follows the retry schedule.
"""

from __future__ import annotations


class DeliveryError(Exception):
    """A transient delivery failure that should be retried."""


class PermanentDeliveryError(DeliveryError):
    """A failure that retrying cannot fix; the outbox marks it ``failed``."""
