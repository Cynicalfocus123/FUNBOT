"""Support tickets: customer threads, staff desk, attachments and stats."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from app.db import Database, _MIGRATIONS
from app.util import iso, utc_now
from tests.support import execute, fetchone, fund, signup, signup_admin

#: A minimal file that starts with the real PNG signature.
_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
_PDF = b"%PDF-1.4\n%fake body\n"
_TXT = b"hello from the customer\n"
_MAX_BYTES = 2 * 1024 * 1024
_ADMIN_KEY = "ticket-admin-key"


class TicketApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.db_path = self.tmp_path / "panel.db"
        self.upload_dir = self.tmp_path / "uploads" / "tickets"
        self.settings = Settings(
            database_path=self.db_path,
            embed_worker=False,
            allow_url_expansion=False,
            log_level="WARNING",
            admin_api_key=_ADMIN_KEY,
            ticket_upload_dir=self.upload_dir,
        )
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.client.cookies.clear()

        self.tokens: dict[str, str] = {}
        self.tokens["admin"] = signup_admin(
            self.client, self.db_path, username="admin"
        )["token"]
        self.tokens["alice"] = signup(self.client, username="alice")["token"]
        self.tokens["bob"] = signup(self.client, username="bob")["token"]
        fund(self.db_path, "alice", 1_000_000)
        self.admin_id = self._id_of("admin")

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    # -- helpers -----------------------------------------------------------
    def auth(self, who: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.tokens[who]}"}

    def get(self, who: str, url: str, **kwargs):
        return self.client.get(url, headers=self.auth(who), **kwargs)

    def post(self, who: str, url: str, **kwargs):
        return self.client.post(url, headers=self.auth(who), **kwargs)

    def patch(self, who: str, url: str, **kwargs):
        return self.client.patch(url, headers=self.auth(who), **kwargs)

    def _id_of(self, username: str) -> int:
        row = fetchone(self.db_path, "SELECT id FROM users WHERE username = ?", (username,))
        assert row is not None
        return int(row["id"])

    def public_id_of(self, username: str) -> str:
        row = fetchone(
            self.db_path, "SELECT public_id FROM users WHERE username = ?", (username,)
        )
        assert row is not None
        return row["public_id"]

    def rows(self, statement: str, params: tuple = ()):
        connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        try:
            return connection.execute(statement, params).fetchall()
        finally:
            connection.close()

    def count(self, statement: str, params: tuple = ()) -> int:
        return int(self.rows(statement, params)[0]["n"])

    def create_ticket(self, who: str = "alice", **overrides):
        body = {
            "subject": "Order stuck in queue",
            "category": "order",
            "body": "My order has been pending for two days now.",
        }
        body.update(overrides)
        return self.post(who, "/me/tickets", json=body)

    def order_for(self, who: str = "alice") -> str:
        response = self.post(
            who,
            "/orders",
            json={
                "service_code": "ig_followers",
                "target": "https://www.instagram.com/some.user/",
                "quantity": 250,
            },
        )
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()["id"]

    # -- 3. create / reply / close flow ------------------------------------
    def test_create_reply_close_flow_sets_the_right_statuses(self) -> None:
        created = self.create_ticket()
        self.assertEqual(created.status_code, 201, created.text)
        ticket = created.json()
        public_id = ticket["public_id"]
        self.assertEqual(ticket["status"], "open")
        self.assertEqual(ticket["priority"], "normal")
        self.assertEqual(ticket["category"], "order")
        self.assertIsNone(ticket["first_response_at"])
        self.assertIsNone(ticket["resolved_at"])
        self.assertEqual(ticket["username"], "alice")
        self.assertEqual(ticket["user_public_id"], self.public_id_of("alice"))
        self.assertEqual(len(ticket["replies"]), 1)
        self.assertEqual(ticket["replies"][0]["body"], "My order has been pending for two days now.")
        self.assertFalse(ticket["replies"][0]["is_staff"])
        self.assertFalse(ticket["replies"][0]["internal_note"])

        self.assertEqual(self.count("SELECT COUNT(*) AS n FROM tickets WHERE status = 'open'"), 1)

        # Staff answer -> pending_customer + first_response_at.
        reply = self.client.post(
            f"/admin/tickets/{public_id}/reply",
            headers=self.auth("admin"),
            data={"body": "Thanks, I have requeued it for you."},
        )
        self.assertEqual(reply.status_code, 200, reply.text)
        body = reply.json()
        self.assertEqual(body["status"], "pending_customer")
        self.assertIsNotNone(body["first_response_at"])
        self.assertIsNone(body["assigned_to"])  # assignment is an explicit staff action
        self.assertTrue(body["replies"][-1]["is_staff"])
        self.assertEqual(body["reply_count"], 2)

        # Customer answers -> pending_staff again.
        customer_reply = self.client.post(
            f"/me/tickets/{public_id}/reply",
            headers=self.auth("alice"),
            data={"body": "It is moving now, thank you."},
        )
        self.assertEqual(customer_reply.status_code, 200, customer_reply.text)
        self.assertEqual(customer_reply.json()["status"], "pending_staff")
        self.assertEqual(len(customer_reply.json()["replies"]), 3)
        self.assertFalse(customer_reply.json()["replies"][-1]["is_staff"])

        # Close -> closed + resolved_at.
        closed = self.post("alice", f"/me/tickets/{public_id}/close")
        self.assertEqual(closed.status_code, 200, closed.text)
        self.assertEqual(closed.json()["status"], "closed")
        self.assertIsNotNone(closed.json()["resolved_at"])

        again = self.post("alice", f"/me/tickets/{public_id}/close")
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(
            self.count("SELECT COUNT(*) AS n FROM audit_log WHERE action = 'ticket.status'"), 3
        )

        listed = self.get("alice", "/me/tickets")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual([row["public_id"] for row in listed.json()], [public_id])
        self.assertEqual(listed.json()[0]["reply_count"], 3)
        self.assertEqual(self.get("alice", "/me/tickets?status=closed").json()[0]["public_id"], public_id)
        self.assertEqual(self.get("alice", "/me/tickets?status=open").json(), [])
        self.assertEqual(self.get("alice", "/me/tickets?status=nonsense").status_code, 422)

        detail = self.get("alice", f"/me/tickets/{public_id}")
        self.assertEqual(detail.status_code, 200, detail.text)
        self.assertEqual(len(detail.json()["replies"]), 3)

    def test_reply_and_create_validation(self) -> None:
        self.assertEqual(
            self.create_ticket(subject="ab").status_code, 422
        )
        self.assertEqual(self.create_ticket(body="tiny").status_code, 422)
        self.assertEqual(self.create_ticket(category="nope").status_code, 422)

        public_id = self.create_ticket().json()["public_id"]
        short_reply = self.client.post(
            f"/me/tickets/{public_id}/reply",
            headers=self.auth("alice"),
            data={"body": "no"},
        )
        self.assertEqual(short_reply.status_code, 422, short_reply.text)
        missing_body = self.client.post(
            f"/me/tickets/{public_id}/reply", headers=self.auth("alice")
        )
        self.assertEqual(missing_body.status_code, 422, missing_body.text)

        # A staff reply needs a real author: X-Admin-Key alone is not enough.
        by_key = self.client.post(
            f"/admin/tickets/{public_id}/reply",
            headers={"X-Admin-Key": _ADMIN_KEY},
            data={"body": "answered with the key only"},
        )
        self.assertEqual(by_key.status_code, 400, by_key.text)

    # -- 3. isolation -------------------------------------------------------
    def test_user_cannot_read_another_users_ticket(self) -> None:
        public_id = self.create_ticket().json()["public_id"]

        self.assertEqual(self.get("bob", f"/me/tickets/{public_id}").status_code, 404)
        self.assertEqual(
            self.client.post(
                f"/me/tickets/{public_id}/reply",
                headers=self.auth("bob"),
                data={"body": "I want to hijack this thread."},
            ).status_code,
            404,
        )
        self.assertEqual(self.post("bob", f"/me/tickets/{public_id}/close").status_code, 404)
        self.assertEqual(self.get("bob", "/me/tickets").json(), [])

        # Admin can read it, and staff can filter by the owner's name.
        self.assertEqual(self.get("admin", f"/admin/tickets/{public_id}").status_code, 200)
        search = self.get("admin", "/admin/tickets?search=alice")
        self.assertEqual([row["public_id"] for row in search.json()], [public_id])

        # Unauthenticated access is a 401, not a 404.
        self.client.cookies.clear()
        self.assertEqual(self.client.get(f"/me/tickets/{public_id}").status_code, 401)

    # -- 3/5. internal notes ------------------------------------------------
    def test_internal_notes_are_hidden_from_the_customer(self) -> None:
        public_id = self.create_ticket().json()["public_id"]
        note = self.client.post(
            f"/admin/tickets/{public_id}/reply",
            headers=self.auth("admin"),
            data={"body": "Suspected duplicate: check order history.", "internal_note": "true"},
        )
        self.assertEqual(note.status_code, 200, note.text)
        note_body = note.json()
        self.assertEqual(note_body["status"], "open")  # internal note is not a customer response
        self.assertIsNone(note_body["first_response_at"])
        self.assertTrue(note_body["replies"][-1]["internal_note"])

        customer_view = self.get("alice", f"/me/tickets/{public_id}").json()
        self.assertEqual(len(customer_view["replies"]), 1)
        self.assertNotIn("Suspected duplicate", str(customer_view))
        self.assertFalse(any(reply["internal_note"] for reply in customer_view["replies"]))
        self.assertEqual(customer_view["reply_count"], 1)

        staff_view = self.get("admin", f"/admin/tickets/{public_id}").json()
        self.assertEqual(len(staff_view["replies"]), 2)
        self.assertTrue(staff_view["replies"][-1]["internal_note"])

        pending = self.get("alice", "/me/tickets?status=pending_customer").json()
        self.assertEqual(pending, [])

    def test_first_response_at_is_set_only_once(self) -> None:
        public_id = self.create_ticket().json()["public_id"]
        first = self.client.post(
            f"/admin/tickets/{public_id}/reply",
            headers=self.auth("admin"),
            data={"body": "First answer from staff."},
        )
        self.assertEqual(first.status_code, 200, first.text)
        first_response_at = first.json()["first_response_at"]
        self.assertIsNotNone(first_response_at)

        second = self.client.post(
            f"/admin/tickets/{public_id}/reply",
            headers=self.auth("admin"),
            data={"body": "Second answer from staff."},
        )
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(second.json()["first_response_at"], first_response_at)
        self.assertEqual(
            self.count(
                "SELECT COUNT(*) AS n FROM tickets WHERE first_response_at IS NOT NULL"
            ),
            1,
        )

    # -- 4. priority --------------------------------------------------------
    def test_priority_auto_escalation_and_no_urgent_for_customers(self) -> None:
        payment = self.create_ticket(category="payment", subject="Payment not credited")
        self.assertEqual(payment.status_code, 201, payment.text)
        self.assertEqual(payment.json()["priority"], "high")

        plain = self.create_ticket(category="account", subject="Change my email please")
        self.assertEqual(plain.json()["priority"], "normal")

        requested_high = self.create_ticket(
            category="other", subject="Please look at this", priority="high"
        )
        self.assertEqual(requested_high.json()["priority"], "high")

        urgent = self.create_ticket(
            category="other", subject="Urgent urgent urgent", priority="urgent"
        )
        self.assertEqual(urgent.status_code, 422, urgent.text)

        # A linked failed order escalates to high as well.
        order_public_id = self.order_for()
        execute(
            self.db_path,
            "UPDATE orders SET status = 'failed' WHERE public_id = ?",
            (order_public_id,),
        )
        escalated = self.create_ticket(
            category="order",
            subject="My order failed",
            order_public_id=order_public_id,
        )
        self.assertEqual(escalated.status_code, 201, escalated.text)
        self.assertEqual(escalated.json()["priority"], "high")
        self.assertEqual(escalated.json()["order_public_id"], order_public_id)

        # The order must belong to the caller.
        foreign = self.post(
            "bob",
            "/me/tickets",
            json={
                "subject": "Someone else's order",
                "category": "order",
                "body": "Trying to attach a foreign order.",
                "order_public_id": order_public_id,
            },
        )
        self.assertEqual(foreign.status_code, 404, foreign.text)
        self.assertEqual(
            self.create_ticket(order_public_id="does-not-exist").status_code, 404
        )

    # -- 9. quota -----------------------------------------------------------
    def test_sixth_open_ticket_is_429(self) -> None:
        for index in range(5):
            created = self.create_ticket(
                category="other", subject=f"Ticket number {index}"
            )
            self.assertEqual(created.status_code, 201, created.text)

        sixth = self.create_ticket(category="other", subject="One too many")
        self.assertEqual(sixth.status_code, 429, sixth.text)
        self.assertIn("5", sixth.json()["detail"])

        public_id = self.get("alice", "/me/tickets").json()[0]["public_id"]
        self.assertEqual(self.post("alice", f"/me/tickets/{public_id}/close").status_code, 200)
        reopened = self.create_ticket(category="other", subject="Room again")
        self.assertEqual(reopened.status_code, 201, reopened.text)

        # The quota is per customer.
        self.assertEqual(
            self.create_ticket("bob", category="other", subject="Bob's first").status_code, 201
        )

    # -- 6. attachments -----------------------------------------------------
    def test_attachment_size_type_and_signature_rejection(self) -> None:
        public_id = self.create_ticket().json()["public_id"]
        url = f"/me/tickets/{public_id}/reply"
        headers = self.auth("alice")

        too_many = self.client.post(
            url,
            headers=headers,
            data={"body": "four files at once"},
            files=[
                ("files", (f"shot{index}.png", _PNG, "image/png"))
                for index in range(4)
            ],
        )
        self.assertEqual(too_many.status_code, 422, too_many.text)

        too_big = self.client.post(
            url,
            headers=headers,
            data={"body": "one huge file"},
            files=[("files", ("huge.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * _MAX_BYTES, "image/png"))],
        )
        self.assertEqual(too_big.status_code, 413, too_big.text)

        bad_extension = self.client.post(
            url,
            headers=headers,
            data={"body": "executable smuggled in"},
            files=[("files", ("payload.exe", b"MZ\x90\x00", "application/octet-stream"))],
        )
        self.assertEqual(bad_extension.status_code, 415, bad_extension.text)

        bad_signature = self.client.post(
            url,
            headers=headers,
            data={"body": "a text file wearing a png name"},
            files=[("files", ("fake.png", b"this is not a png", "image/png"))],
        )
        self.assertEqual(bad_signature.status_code, 415, bad_signature.text)
        self.assertIn("content does not match", bad_signature.json()["detail"])

        # Nothing was stored for the rejected uploads.
        self.assertFalse(self.upload_dir.exists() and any(self.upload_dir.iterdir()))

        accepted = self.client.post(
            url,
            headers=headers,
            data={"body": "Here are the files you asked for."},
            files=[
                ("files", ("shot.png", _PNG, "image/png")),
                ("files", ("receipt.pdf", _PDF, "application/pdf")),
                ("files", ("notes.txt", _TXT, "text/plain")),
            ],
        )
        self.assertEqual(accepted.status_code, 200, accepted.text)
        attachments = accepted.json()["replies"][-1]["attachments"]
        self.assertEqual(len(attachments), 3)
        self.assertEqual(
            [item["original_name"] for item in attachments],
            ["shot.png", "receipt.pdf", "notes.txt"],
        )
        self.assertEqual([item["mime"] for item in attachments], ["image/png", "application/pdf", "text/plain"])
        self.assertEqual(attachments[0]["size_bytes"], len(_PNG))
        self.assertEqual(attachments[0]["url"], f"/tickets/attachments/{attachments[0]['id']}")

        stored_rows = self.rows("SELECT * FROM ticket_attachments ORDER BY id")
        self.assertEqual(len(stored_rows), 3)
        for row in stored_rows:
            stored_name = row["stored_name"]
            self.assertNotIn("/", stored_name)
            self.assertEqual(len(stored_name.split(".")[0]), 32)  # random uuid hex
            self.assertNotIn(stored_name, (row["original_name"], "shot.png"))
            self.assertTrue((self.upload_dir / stored_name).is_file())

    def test_attachment_download_permission(self) -> None:
        public_id = self.create_ticket().json()["public_id"]
        uploaded = self.client.post(
            f"/me/tickets/{public_id}/reply",
            headers=self.auth("alice"),
            data={"body": "The evidence is attached."},
            files=[("files", ("shot.png", _PNG, "image/png"))],
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        attachment = uploaded.json()["replies"][-1]["attachments"][0]
        url = f"/tickets/attachments/{attachment['id']}"

        owner = self.get("alice", url)
        self.assertEqual(owner.status_code, 200, owner.text)
        self.assertEqual(owner.content, _PNG)
        self.assertTrue(
            owner.headers["content-disposition"].startswith("attachment"),
            owner.headers["content-disposition"],
        )
        self.assertIn("shot.png", owner.headers["content-disposition"])

        admin = self.get("admin", url)
        self.assertEqual(admin.status_code, 200, admin.text)
        self.assertEqual(admin.content, _PNG)

        by_key = self.client.get(url, headers={"X-Admin-Key": _ADMIN_KEY})
        self.assertEqual(by_key.status_code, 200, by_key.text)

        self.assertEqual(self.get("bob", url).status_code, 404)
        self.client.cookies.clear()
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.get("alice", "/tickets/attachments/9999").status_code, 404)

    # -- 5. staff desk ------------------------------------------------------
    def test_staff_filters_patch_and_canned_responses(self) -> None:
        order_ticket = self.create_ticket(category="order", subject="Where is my order")
        payment_ticket = self.create_ticket(category="payment", subject="Payment missing")
        order_id = order_ticket.json()["public_id"]
        payment_id = payment_ticket.json()["public_id"]

        self.assertEqual(
            [row["public_id"] for row in self.get("admin", "/admin/tickets?status=open").json()],
            [payment_id, order_id],
        )
        self.assertEqual(
            [row["public_id"] for row in self.get("admin", "/admin/tickets?priority=high").json()],
            [payment_id],
        )
        self.assertEqual(
            [row["public_id"] for row in self.get("admin", "/admin/tickets?category=order").json()],
            [order_id],
        )
        self.assertEqual(
            [row["public_id"] for row in self.get("admin", "/admin/tickets?search=Payment").json()],
            [payment_id],
        )
        self.assertEqual(
            self.get("admin", "/admin/tickets?assigned=unassigned").json()[0]["public_id"],
            payment_id,
        )
        self.assertEqual(
            self.get("admin", "/admin/tickets?limit=1").json()[0]["public_id"], payment_id
        )
        self.assertEqual(self.get("admin", "/admin/tickets?status=nonsense").status_code, 422)
        self.assertEqual(
            self.client.get(
                "/admin/tickets?assigned=me", headers={"X-Admin-Key": _ADMIN_KEY}
            ).status_code,
            400,
        )
        self.assertEqual(
            [row["public_id"] for row in self.get("admin", "/admin/tickets?assigned=me").json()],
            [],
        )

        # Status change -> resolved_at plus an audit row.
        resolved = self.patch("admin", f"/admin/tickets/{order_id}", json={"status": "resolved"})
        self.assertEqual(resolved.status_code, 200, resolved.text)
        self.assertEqual(resolved.json()["status"], "resolved")
        self.assertIsNotNone(resolved.json()["resolved_at"])
        self.assertEqual(
            len(self.rows("SELECT * FROM audit_log WHERE action = 'ticket.status'")), 1
        )

        # Priority change -> audited.
        urgent = self.patch("admin", f"/admin/tickets/{payment_id}", json={"priority": "urgent"})
        self.assertEqual(urgent.status_code, 200, urgent.text)
        self.assertEqual(urgent.json()["priority"], "urgent")
        self.assertEqual(
            len(self.rows("SELECT * FROM audit_log WHERE action = 'ticket.priority'")), 1
        )

        # Assignment -> audited, and it shows up in the assigned filter.
        assigned = self.patch(
            "admin",
            f"/admin/tickets/{payment_id}",
            json={"assigned_to": self.public_id_of("admin")},
        )
        self.assertEqual(assigned.status_code, 200, assigned.text)
        self.assertEqual(assigned.json()["assigned_to"], self.public_id_of("admin"))
        self.assertEqual(
            [row["public_id"] for row in self.get("admin", "/admin/tickets?assigned=me").json()],
            [payment_id],
        )
        assigned_rows = self.rows("SELECT * FROM audit_log WHERE action = 'ticket.assigned'")
        self.assertEqual(len(assigned_rows), 1)
        self.assertEqual(
            self.patch(
                "admin", f"/admin/tickets/{payment_id}", json={"assigned_to": "unassigned"}
            ).json()["assigned_to"],
            None,
        )
        self.assertEqual(
            self.patch("admin", f"/admin/tickets/{payment_id}", json={"assigned_to": "bob"}).status_code,
            422,
        )
        self.assertEqual(
            self.patch("admin", "/admin/tickets/missing", json={"status": "resolved"}).status_code,
            404,
        )

        # Canned responses: create, list, edit, enable/disable - never delete.
        canned = self.post(
            "admin",
            "/admin/canned-responses",
            json={"title": "Ask for order id", "body": "Could you share the order id?"},
        )
        self.assertEqual(canned.status_code, 201, canned.text)
        canned_body = canned.json()
        self.assertEqual(canned_body["created_by"], "admin")
        self.assertTrue(canned_body["enabled"])

        disabled = self.patch(
            "admin", f"/admin/canned-responses/{canned_body['id']}", json={"enabled": False}
        )
        self.assertEqual(disabled.status_code, 200, disabled.text)
        self.assertFalse(disabled.json()["enabled"])
        self.assertEqual(
            self.patch(
                "admin",
                f"/admin/canned-responses/{canned_body['id']}",
                json={"title": "Ask for the order id", "enabled": True},
            ).json()["title"],
            "Ask for the order id",
        )
        self.assertEqual(
            [row["title"] for row in self.get("admin", "/admin/canned-responses?enabled=true").json()],
            ["Ask for the order id"],
        )
        self.assertEqual(
            self.client.delete(
                f"/admin/canned-responses/{canned_body['id']}", headers=self.auth("admin")
            ).status_code,
            405,
        )
        self.assertEqual(
            self.patch("admin", "/admin/canned-responses/999", json={"enabled": False}).status_code,
            404,
        )

        # A staff reply can be driven by a canned response.
        via_canned = self.client.post(
            f"/admin/tickets/{order_id}/reply",
            headers=self.auth("admin"),
            data={"canned_id": str(canned_body["id"])},
        )
        self.assertEqual(via_canned.status_code, 200, via_canned.text)
        self.assertEqual(via_canned.json()["status"], "pending_customer")
        self.assertEqual(
            via_canned.json()["replies"][-1]["body"],
            "Could you share the order id?",
        )

    # -- 7. stats -----------------------------------------------------------
    def test_stats_math(self) -> None:
        self.assertEqual(self.get("admin", "/admin/tickets/stats").json()["open_total"], 0)

        first_ticket = self.create_ticket(category="payment", subject="Payment problem")
        second_ticket = self.create_ticket(category="other", subject="Something else")
        first_id = first_ticket.json()["public_id"]
        second_id = second_ticket.json()["public_id"]

        now = utc_now().replace(microsecond=0)
        created = now - timedelta(hours=5)
        execute(
            self.db_path,
            "UPDATE tickets SET created_at = ?, first_response_at = ?, status = ?"
            " WHERE public_id = ?",
            (iso(created), iso(created + timedelta(hours=1)), "pending_customer", first_id),
        )
        execute(
            self.db_path,
            "UPDATE tickets SET created_at = ?, resolved_at = ?, status = ?"
            " WHERE public_id = ?",
            (iso(created), iso(created + timedelta(hours=2)), "resolved", second_id),
        )
        # A ticket outside both windows must not affect the averages.
        old = now - timedelta(days=40)
        execute(
            self.db_path,
            "INSERT INTO tickets (public_id, user_id, subject, category, priority, status,"
            " created_at, updated_at, first_response_at)"
            " VALUES ('old-ticket', ?, 'Ancient', 'other', 'low', 'open', ?, ?, ?)",
            (self._id_of("alice"), iso(old), iso(old), iso(old + timedelta(seconds=600))),
        )

        stats = self.get("admin", "/admin/tickets/stats")
        self.assertEqual(stats.status_code, 200, stats.text)
        body = stats.json()
        self.assertEqual(body["open_by_priority"]["high"], 1)
        self.assertEqual(body["open_by_priority"]["normal"], 0)
        self.assertEqual(body["open_by_priority"]["low"], 1)
        self.assertEqual(body["open_by_priority"]["urgent"], 0)
        self.assertEqual(body["open_total"], 2)

        self.assertEqual(body["first_response"]["7d"]["count"], 1)
        self.assertAlmostEqual(body["first_response"]["7d"]["avg_seconds"], 3600.0, places=1)
        self.assertEqual(body["first_response"]["30d"]["count"], 1)
        self.assertAlmostEqual(body["first_response"]["30d"]["avg_seconds"], 3600.0, places=1)

        self.assertEqual(body["resolution"]["7d"]["count"], 1)
        self.assertAlmostEqual(body["resolution"]["7d"]["avg_seconds"], 7200.0, places=1)
        self.assertEqual(body["resolution"]["30d"]["count"], 1)
        self.assertAlmostEqual(body["resolution"]["30d"]["avg_seconds"], 7200.0, places=1)

    # -- 1/2. schema --------------------------------------------------------
    def test_migration_v6_schema(self) -> None:
        self.assertIn(6, [version for version, _ in _MIGRATIONS])

        def columns(table: str) -> set[str]:
            return {row["name"] for row in self.rows(f"PRAGMA table_info({table})")}

        self.assertEqual(
            columns("tickets"),
            {
                "id", "public_id", "user_id", "subject", "category", "priority",
                "status", "order_id", "assigned_to", "created_at", "updated_at",
                "first_response_at", "resolved_at",
            },
        )
        self.assertEqual(
            columns("ticket_replies"),
            {
                "id", "ticket_id", "author_id", "is_staff", "body", "internal_note",
                "created_at",
            },
        )
        self.assertEqual(
            columns("ticket_attachments"),
            {
                "id", "reply_id", "stored_name", "original_name", "mime",
                "size_bytes", "created_at",
            },
        )
        self.assertEqual(
            columns("canned_responses"),
            {"id", "title", "body", "enabled", "created_by", "created_at"},
        )

        with self.assertRaises(sqlite3.IntegrityError):
            execute(
                self.db_path,
                "INSERT INTO tickets (public_id, user_id, subject, category,"
                " created_at, updated_at) VALUES ('bad-cat', ?, 'x', 'billing', ?, ?)",
                (self.admin_id, iso(), iso()),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            execute(
                self.db_path,
                "INSERT INTO tickets (public_id, user_id, subject, category, priority,"
                " created_at, updated_at) VALUES ('bad-pri', ?, 'x', 'other', 'asap', ?, ?)",
                (self.admin_id, iso(), iso()),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            execute(
                self.db_path,
                "INSERT INTO tickets (public_id, user_id, subject, category, status,"
                " created_at, updated_at) VALUES ('bad-status', ?, 'x', 'other', 'waiting', ?, ?)",
                (self.admin_id, iso(), iso()),
            )
        # Foreign keys are per-connection in SQLite: opt in before asserting one.
        connection = sqlite3.connect(str(self.db_path))
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO tickets (public_id, user_id, subject, category,"
                    " created_at, updated_at) VALUES ('dup', 999999, 'x', 'other', ?, ?)",
                    (iso(), iso()),
                )
        finally:
            connection.close()

        # The migration is applied once and re-running it is a no-op.
        import asyncio

        async def migrate_again() -> None:
            db = Database(str(self.db_path))
            await db.connect()
            try:
                await db.migrate()
                row = await db.fetchone("SELECT COUNT(*) AS n FROM schema_version")
                self.assertEqual(int(row["n"]), len(_MIGRATIONS))
            finally:
                await db.close()

        asyncio.run(migrate_again())


if __name__ == "__main__":
    unittest.main()
