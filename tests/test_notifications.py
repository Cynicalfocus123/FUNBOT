"""Notifications: transactional outbox, preferences, webhooks, retries."""

from __future__ import annotations

import hashlib
import hmac
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from app.db import Database
from app.notify import sender, webhook
from app.notify.errors import PermanentDeliveryError
from app.notify.outbox import enqueue_email, enqueue_for_user, maybe_balance_low
from app.util import iso, parse_iso, utc_now
from tests.support import fund, signup, signup_admin

_EVENTS = ["order.completed"]


class NotificationOutboxTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = Database(":memory:")
        self.addAsyncCleanup(self.db.close)
        await self.db.migrate()
        self.user_id = await self._insert_user("alice")

    async def _insert_user(self, username: str, *, email: str | None = None) -> int:
        return await self.db.execute(
            "INSERT INTO users (public_id, username, email, password_hash,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                f"u-{username}",
                username,
                email or f"{username}@example.com",
                "hash",
                iso(),
                iso(),
            ),
        )

    async def _count(self, event: str | None = None) -> int:
        if event is None:
            row = await self.db.fetchone(
                "SELECT COUNT(*) AS n FROM notification_outbox"
            )
        else:
            row = await self.db.fetchone(
                "SELECT COUNT(*) AS n FROM notification_outbox WHERE event = ?",
                (event,),
            )
        return int(row["n"])

    # -- 1. transaction semantics -----------------------------------------
    async def test_outbox_row_rolls_back_with_the_change(self) -> None:
        with self.assertRaises(RuntimeError):
            async with self.db.transaction() as conn:
                await enqueue_email(
                    conn,
                    user_id=self.user_id,
                    event="order.completed",
                    target="alice@example.com",
                    payload={"order_id": "o-1"},
                )
                inside = await conn.execute_fetchall(
                    "SELECT COUNT(*) AS n FROM notification_outbox"
                )
                self.assertEqual(int(inside[0]["n"]), 1)
                raise RuntimeError("force rollback")
        self.assertEqual(await self._count(), 0)

        async with self.db.transaction() as conn:
            await enqueue_email(
                conn,
                user_id=self.user_id,
                event="order.completed",
                target="alice@example.com",
                payload={"order_id": "o-1"},
            )
        self.assertEqual(await self._count(), 1)

    # -- 2. preferences ----------------------------------------------------
    async def test_email_preferences_are_respected(self) -> None:
        async with self.db.transaction() as conn:
            await conn.execute(
                "INSERT INTO user_notification_prefs (user_id, email_order_updates,"
                " email_ticket_replies, email_low_balance) VALUES (?, 0, 0, 0)",
                (self.user_id,),
            )
            await enqueue_for_user(
                conn,
                user_id=self.user_id,
                event="order.completed",
                payload={"order_id": "o-1"},
            )
            await enqueue_for_user(
                conn,
                user_id=self.user_id,
                event="ticket.staff_reply",
                payload={"ticket_id": "t-1"},
            )
            await maybe_balance_low(conn, self.user_id, 10, Settings())
        self.assertEqual(await self._count(), 0)

        async with self.db.transaction() as conn:
            await conn.execute(
                "UPDATE user_notification_prefs SET email_order_updates = 1,"
                " email_ticket_replies = 1, email_low_balance = 1 WHERE user_id = ?",
                (self.user_id,),
            )
            await enqueue_for_user(
                conn,
                user_id=self.user_id,
                event="order.completed",
                payload={"order_id": "o-1"},
            )
        self.assertEqual(await self._count("order.completed"), 1)

    # -- 3. low balance once per 24h --------------------------------------
    async def test_low_balance_fires_only_once_per_24_hours(self) -> None:
        settings = Settings(low_balance_cents=1000)
        start = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        async with self.db.transaction() as conn:
            self.assertTrue(
                await maybe_balance_low(
                    conn, self.user_id, 500, settings, now=start
                )
            )
            self.assertFalse(
                await maybe_balance_low(
                    conn,
                    self.user_id,
                    500,
                    settings,
                    now=start + timedelta(hours=23),
                )
            )
        self.assertEqual(await self._count("balance.low"), 1)

        async with self.db.transaction() as conn:
            self.assertTrue(
                await maybe_balance_low(
                    conn,
                    self.user_id,
                    500,
                    settings,
                    now=start + timedelta(hours=25),
                )
            )
        self.assertEqual(await self._count("balance.low"), 2)


class WebhookTests(unittest.IsolatedAsyncioTestCase):
    def test_signature_matches_hmac_sha256(self) -> None:
        secret = "s3cret"
        timestamp = "1767225600"
        body = '{"event": "order.completed"}'
        expected = hmac.new(
            secret.encode(), f"{timestamp}.{body}".encode(), hashlib.sha256
        ).hexdigest()
        self.assertEqual(webhook.compute_signature(secret, timestamp, body), expected)
        self.assertEqual(
            webhook.signature_header(secret, timestamp, body), f"sha256={expected}"
        )

    async def test_send_posts_the_signed_headers(self) -> None:
        captured: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["signature"] = request.headers.get("x-smm-signature")
            captured["timestamp"] = request.headers.get("x-smm-timestamp")
            captured["event"] = request.headers.get("x-smm-event")
            captured["body"] = request.content
            return httpx.Response(200)

        now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        payload = {"event": "order.completed", "order_id": "o-1"}
        await webhook.send(
            "https://hooks.example.com/notify",
            "s3cret",
            "order.completed",
            payload,
            now=now,
            transport=httpx.MockTransport(handler),
            resolver=lambda _host: True,
        )
        body = captured["body"].decode()
        self.assertEqual(captured["event"], "order.completed")
        self.assertEqual(captured["timestamp"], str(int(now.timestamp())))
        self.assertEqual(
            captured["signature"],
            webhook.signature_header("s3cret", str(int(now.timestamp())), body),
        )

    def test_private_and_loopback_urls_are_rejected(self) -> None:
        for url in (
            "https://127.0.0.1/hook",
            "https://localhost/hook",
            "https://10.0.0.5/hook",
        ):
            with self.subTest(url=url):
                with self.assertRaises(PermanentDeliveryError):
                    webhook.validate_webhook_url(url)
        with self.assertRaises(PermanentDeliveryError):
            webhook.validate_webhook_url("http://example.com/hook")


class SenderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = Database(":memory:")
        self.addAsyncCleanup(self.db.close)
        await self.db.migrate()
        self.user_id = await self.db.execute(
            "INSERT INTO users (public_id, username, email, password_hash,"
            " created_at, updated_at) VALUES ('u-1', 'alice', 'alice@example.com',"
            " 'hash', ?, ?)",
            (iso(), iso()),
        )

    async def _row(self, row_id: int):
        return await self.db.fetchone(
            "SELECT * FROM notification_outbox WHERE id = ?", (row_id,)
        )

    async def test_retry_schedule_then_failed(self) -> None:
        settings = Settings(smtp_host="", low_balance_cents=1000)
        moment = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        async with self.db.transaction() as conn:
            row_id = await enqueue_email(
                conn,
                user_id=self.user_id,
                event="order.completed",
                target="alice@example.com",
                payload={"order_id": "o-1"},
                now=moment,
            )

        async def failing(_settings, _recipient, _event, _payload) -> None:
            raise RuntimeError("temporary relay failure")

        self.assertEqual([sender.retry_delay_minutes(i) for i in range(1, 6)],
                         [1, 5, 30, 120, 600])

        expected_delays = [1, 5, 30, 120]
        for attempt, minutes in enumerate(expected_delays, start=1):
            await sender.run_once(
                db=self.db,
                settings=settings,
                now=moment,
                email_sender=failing,
            )
            row = await self._row(row_id)
            self.assertEqual(row["status"], "pending")
            self.assertEqual(int(row["attempts"]), attempt)
            self.assertEqual(
                parse_iso(row["next_attempt_at"]),
                moment + timedelta(minutes=minutes),
            )
            moment = parse_iso(row["next_attempt_at"])

        await sender.run_once(
            db=self.db, settings=settings, now=moment, email_sender=failing
        )
        row = await self._row(row_id)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(int(row["attempts"]), sender.MAX_ATTEMPTS)
        self.assertIn("temporary relay failure", row["last_error"])

    async def test_missing_smtp_marks_failed_without_retry(self) -> None:
        settings = Settings(smtp_host="")
        moment = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        async with self.db.transaction() as conn:
            row_id = await enqueue_email(
                conn,
                user_id=self.user_id,
                event="order.completed",
                target="alice@example.com",
                payload={"order_id": "o-1"},
                now=moment,
            )
        summary = await sender.run_once(db=self.db, settings=settings, now=moment)
        self.assertEqual(summary["failed"], 1)
        row = await self._row(row_id)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["last_error"], "smtp not configured")


class NotificationApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "panel.db"
        self.settings = Settings(
            database_path=self.db_path,
            embed_worker=False,
            run_scheduler=False,
            allow_url_expansion=False,
            log_level="WARNING",
        )
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.client.cookies.clear()
        self.alice = signup(self.client, username="alice")
        self.alice_token = self.alice["token"]
        self.admin = signup_admin(self.client, self.db_path, username="admin")
        self.admin_token = self.admin["token"]
        fund(self.db_path, "alice", 1_000_000)

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def _auth(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    def _rows(self, statement: str, params: tuple = ()):
        connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        try:
            return connection.execute(statement, params).fetchall()
        finally:
            connection.close()

    def test_preferences_default_and_update(self) -> None:
        default = self.client.get(
            "/me/notification-prefs", headers=self._auth(self.alice_token)
        )
        self.assertEqual(default.status_code, 200, default.text)
        self.assertEqual(
            default.json(),
            {
                "email_order_updates": True,
                "email_ticket_replies": True,
                "email_low_balance": True,
            },
        )

        updated = self.client.put(
            "/me/notification-prefs",
            headers=self._auth(self.alice_token),
            json={"email_order_updates": False},
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertFalse(updated.json()["email_order_updates"])
        self.assertTrue(updated.json()["email_ticket_replies"])

        reloaded = self.client.get(
            "/me/notification-prefs", headers=self._auth(self.alice_token)
        )
        self.assertFalse(reloaded.json()["email_order_updates"])

    def test_private_ip_webhook_url_is_rejected(self) -> None:
        for url in ("https://127.0.0.1/hook", "https://localhost/hook"):
            with self.subTest(url=url):
                response = self.client.post(
                    "/me/webhooks",
                    headers=self._auth(self.alice_token),
                    json={"url": url, "events": _EVENTS},
                )
                self.assertEqual(response.status_code, 422, response.text)

    def test_secret_is_returned_only_at_creation(self) -> None:
        with patch(
            "app.notify.routes.validate_webhook_url",
            return_value="hooks.example.com",
        ):
            created = self.client.post(
                "/me/webhooks",
                headers=self._auth(self.alice_token),
                json={"url": "https://hooks.example.com/notify", "events": _EVENTS},
            )
        self.assertEqual(created.status_code, 201, created.text)
        body = created.json()
        self.assertTrue(body["secret"])
        self.assertEqual(body["events"], _EVENTS)

        listed = self.client.get(
            "/me/webhooks", headers=self._auth(self.alice_token)
        )
        self.assertEqual(listed.status_code, 200, listed.text)
        row = listed.json()[0]
        self.assertNotIn("secret", row)
        self.assertTrue(row["secret_set"])
        self.assertEqual(row["events"], _EVENTS)

    def test_completing_an_order_queues_an_email_row(self) -> None:
        created = self.client.post(
            "/orders",
            headers=self._auth(self.alice_token),
            json={
                "service_code": "ig_followers",
                "target": "https://www.instagram.com/some.user/",
                "quantity": 250,
            },
        )
        self.assertEqual(created.status_code, 202, created.text)
        public_id = created.json()["id"]

        completed = self.client.post(
            f"/admin/orders/{public_id}/complete",
            headers=self._auth(self.admin_token),
        )
        self.assertEqual(completed.status_code, 200, completed.text)

        rows = self._rows(
            "SELECT * FROM notification_outbox WHERE event = 'order.completed'"
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["channel"], "email")
        self.assertEqual(rows[0]["target"], "alice@example.com")

    def test_admin_can_list_and_retry_notifications(self) -> None:
        connection = sqlite3.connect(str(self.db_path))
        try:
            connection.execute(
                "INSERT INTO notification_outbox (channel, user_id, event, target,"
                " payload_json, status, attempts, next_attempt_at, last_error,"
                " created_at) VALUES ('email', NULL, 'order.completed',"
                " 'alice@example.com', '{}', 'failed', 5, NULL, 'boom', ?)",
                (iso(),),
            )
            connection.commit()
        finally:
            connection.close()

        listing = self.client.get(
            "/admin/notifications?status=failed",
            headers=self._auth(self.admin_token),
        )
        self.assertEqual(listing.status_code, 200, listing.text)
        row = listing.json()[0]
        self.assertEqual(row["status"], "failed")

        retried = self.client.post(
            f"/admin/notifications/{row['id']}/retry",
            headers=self._auth(self.admin_token),
        )
        self.assertEqual(retried.status_code, 200, retried.text)
        self.assertEqual(retried.json()["status"], "pending")
        self.assertEqual(retried.json()["attempts"], 0)


if __name__ == "__main__":
    unittest.main()
