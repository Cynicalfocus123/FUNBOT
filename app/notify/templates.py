"""Plain-text and HTML notification templates.

Only the standard library is used. Every value that comes from the database or
from a user is escaped before it reaches the HTML body: a notification must
never be a vector for markup injection.
"""

from __future__ import annotations

import html
from typing import Any, Mapping

#: Human subject line per event. Unknown events fall back to the event name.
_SUBJECTS: dict[str, str] = {
    "order.completed": "Your order is complete",
    "order.partial": "Your order was partially delivered",
    "order.cancelled": "Your order was cancelled",
    "order.failed": "Your order failed and was refunded",
    "ticket.staff_reply": "New reply to your support ticket",
    "deposit.approved": "Your deposit was approved",
    "deposit.rejected": "Your deposit was rejected",
    "balance.low": "Your wallet balance is low",
    "provider.low_balance": "Provider balance is low",
    "order.stuck": "An order is stuck in awaiting",
    "webhook.test": "Test notification",
}

#: Friendly labels for the payload keys rendered in the body.
_LABELS: dict[str, str] = {
    "order_id": "Order",
    "status": "Status",
    "service_code": "Service",
    "quantity": "Quantity",
    "delivered_quantity": "Delivered",
    "charge_cents": "Charged (cents)",
    "refunded_cents": "Refunded (cents)",
    "ticket_id": "Ticket",
    "ticket_subject": "Subject",
    "reply_id": "Reply",
    "deposit_id": "Deposit",
    "amount_cents": "Amount (cents)",
    "method": "Method",
    "note": "Note",
    "balance_cents": "Balance (cents)",
    "threshold_cents": "Warning threshold (cents)",
    "provider_code": "Provider",
    "hours_awaiting": "Hours awaiting",
    "event": "Event",
}

_FOOTER = "This is an automated message from the panel."


def subject_for(event: str) -> str:
    """Subject line for one event (never contains user data)."""
    return _SUBJECTS.get(event, event)


def _display(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _rows(payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for key, value in payload.items():
        if key == "event":
            continue
        rows.append((_LABELS.get(key, key.replace("_", " ").capitalize()), _display(value)))
    return rows


def render(event: str, payload: Mapping[str, Any]) -> tuple[str, str, str]:
    """Return ``(subject, text_body, html_body)`` for one notification."""
    subject = subject_for(event)
    rows = _rows(payload)

    text_lines = [subject, "", "Details:"]
    for label, value in rows:
        text_lines.append(f"- {label}: {value}")
    text_lines.extend(["", _FOOTER])
    text_body = "\n".join(text_lines)

    html_rows = "".join(
        f"<tr><td style=\"padding:4px 12px 4px 0;color:#666\">{html.escape(label)}</td>"
        f"<td style=\"padding:4px 0\">{html.escape(value)}</td></tr>"
        for label, value in rows
    )
    html_body = (
        "<html><body style=\"font-family:Arial,Helvetica,sans-serif;color:#222\">"
        f"<h2 style=\"margin:0 0 12px\">{html.escape(subject)}</h2>"
        "<table style=\"border-collapse:collapse\">"
        f"{html_rows}"
        "</table>"
        f"<p style=\"color:#888;font-size:12px;margin-top:16px\">{html.escape(_FOOTER)}</p>"
        "</body></html>"
    )
    return subject, text_body, html_body
