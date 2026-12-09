"""Referral commissions: earning, reversal, release and withdrawal."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from app.db import Database
from app.models import CommissionStatus
from app.referrals import (
    commission_amount,
    create_commission_for_order,
    release_due_commissions,
    signup_referral_allowed,
)
from app.util import iso
from tests.support import fetchone, fund, signup, signup_admin


class ReferralApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "panel.db"
        self.settings = Settings(
            database_path=self.db_path,
            embed_worker=False,
            run_scheduler=False,
            allow_url_expansion=False,
            log_level="WARNING",
            referral_commission_bps=500,
            referral_hold_days=7,
            referral_min_payout_cents=1,
        )
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.client.cookies.clear()
        self.alice_token = signup(self.client, username="alice")["token"]
        code_row = fetchone(
            self.db_path, "SELECT referral_code FROM users WHERE username = 'alice'"
        )
        self.referral_code = code_row["referral_code"]
        self.bob_token = self._signup_with_referral("bob", self.referral_code)
        self.charlie_token = signup(self.client, username="charlie")["token"]
        self.admin_token = signup_admin(
            self.client, self.db_path, username="admin"
        )["token"]
        fund(self.db_path, "alice", 1_000_000)
        fund(self.db_path, "bob", 1_000_000)
        fund(self.db_path, "charlie", 1_000_000)

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    # -- helpers -----------------------------------------------------------
    def _auth(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    def _signup_with_referral(self, username: str, code: str) -> str:
        response = self.client.post(
            "/auth/signup",
            json={
                "username": username,
                "email": f"{username}@example.com",
                "password": "test-password-123",
                "accept_terms": True,
                "referral_code": code,
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["token"]

    def _rows(self, statement: str, params: tuple = ()):
        connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        try:
            return connection.execute(statement, params).fetchall()
        finally:
            connection.close()

    def _execute(self, statement: str, params: tuple = ()) -> None:
        connection = sqlite3.connect(str(self.db_path))
        try:
            connection.execute(statement, params)
            connection.commit()
        finally:
            connection.close()

    def _user_id(self, username: str) -> int:
        row = fetchone(self.db_path, "SELECT id FROM users WHERE username = ?", (username,))
        assert row is not None
        return int(row["id"])

    def _balance(self, username: str) -> int:
        row = fetchone(
            self.db_path, "SELECT balance_cents FROM users WHERE username = ?", (username,)
        )
        assert row is not None
        return int(row["balance_cents"])

    def _create_order(self, token: str, quantity: int = 10_000) -> str:
        response = self.client.post(
            "/orders",
            headers=self._auth(token),
            json={
                "service_code": "ig_followers",
                "target": "https://www.instagram.com/some.user/",
                "quantity": quantity,
            },
        )
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()["id"]

    def _complete(self, public_id: str) -> None:
        response = self.client.post(
            f"/admin/orders/{public_id}/complete",
            headers=self._auth(self.admin_token),
        )
        self.assertEqual(response.status_code, 200, response.text)

    def _partial(self, public_id: str, delivered: int) -> None:
        response = self.client.post(
            f"/admin/orders/{public_id}/partial",
            headers=self._auth(self.admin_token),
            json={"delivered_quantity": delivered},
        )
        self.assertEqual(response.status_code, 200, response.text)

    def _commissions(self, referrer: str = "alice"):
        return self._rows(
            "SELECT c.* FROM referral_commissions c JOIN users u ON u.id = c.referrer_id"
            " WHERE u.username = ? ORDER BY c.id",
            (referrer,),
        )

    def _make_available(self, referrer: str = "alice") -> None:
        self._execute(
            "UPDATE referral_commissions SET status = 'available'"
            " WHERE referrer_id = ? AND status = 'held'",
            (self._user_id(referrer),),
        )

    # -- 1. earning --------------------------------------------------------
    def test_commission_on_completed_order(self) -> None:
        public_id = self._create_order(self.bob_token, quantity=10_000)  # 1200 cents
        self._complete(public_id)

        commissions = self._commissions()
        self.assertEqual(len(commissions), 1)
        row = commissions[0]
        self.assertEqual(int(row["amount_cents"]), 60)  # 5% of 1200
        self.assertEqual(row["status"], CommissionStatus.HELD.value)
        self.assertEqual(int(row["referrer_id"]), self._user_id("alice"))
        self.assertEqual(int(row["referred_user_id"]), self._user_id("bob"))

        dashboard = self.client.get(
            "/me/referrals", headers=self._auth(self.alice_token)
        )
        self.assertEqual(dashboard.status_code, 200, dashboard.text)
        body = dashboard.json()
        self.assertEqual(body["referral_code"], self.referral_code)
        self.assertIn(f"ref={self.referral_code}", body["share_link"])
        self.assertEqual(body["referred_users"], 1)
        self.assertEqual(body["totals"]["held_cents"], 60)
        item = body["commissions"][0]
        self.assertEqual(item["referred_username"], "bob")
        self.assertNotIn("email", item)
        self.assertNotIn("referred_email", item)

    def test_partial_order_commission_amount(self) -> None:
        public_id = self._create_order(self.bob_token, quantity=10_000)  # 1200 cents
        self._partial(public_id, 5_000)
        commissions = self._commissions()
        self.assertEqual(len(commissions), 1)
        # Half delivered -> 600 cents earned -> 5% -> 30 cents.
        self.assertEqual(int(commissions[0]["amount_cents"]), 30)

    def test_no_zero_amount_commission(self) -> None:
        # 250 units cost 30 cents; delivering 100 earns 12 cents; 5% floors to 0.
        public_id = self._create_order(self.bob_token, quantity=250)
        self._partial(public_id, 100)
        self.assertEqual(self._commissions(), [])

    # -- 3. unreferred -----------------------------------------------------
    def test_unreferred_user_earns_nothing(self) -> None:
        public_id = self._create_order(self.charlie_token, quantity=10_000)
        self._complete(public_id)
        rows = self._rows(
            "SELECT c.* FROM referral_commissions c JOIN users u ON u.id = c.referred_user_id"
            " WHERE u.username = 'charlie'"
        )
        self.assertEqual(rows, [])

    # -- 4. reversal -------------------------------------------------------
    def test_refund_reverses_held_commission(self) -> None:
        public_id = self._create_order(self.bob_token, quantity=10_000)
        self._complete(public_id)
        self.assertEqual(len(self._commissions()), 1)

        # A later partial refund reverses the still-unpaid commission.
        self._partial(public_id, 5_000)
        commissions = self._commissions()
        self.assertEqual(len(commissions), 1)
        self.assertEqual(commissions[0]["status"], CommissionStatus.REVERSED.value)

    def test_paid_commission_reversal_is_carried_forward(self) -> None:
        # First commission: complete, release, withdraw.
        first = self._create_order(self.bob_token, quantity=10_000)  # fee 1200
        self._complete(first)
        self._make_available()
        first_payout = self.client.post(
            "/me/referrals/withdraw", headers=self._auth(self.alice_token)
        )
        self.assertEqual(first_payout.status_code, 200, first_payout.text)
        self.assertEqual(first_payout.json()["paid_cents"], 60)

        # Refunding that order records a -60 adjustment.
        self._partial(first, 5_000)
        adjustments = self._rows("SELECT * FROM referral_adjustments")
        self.assertEqual(len(adjustments), 1)
        self.assertEqual(int(adjustments[0]["amount_cents"]), -60)

        # A second 60-cent commission cannot be withdrawn: the carry cancels it.
        second = self._create_order(self.bob_token, quantity=10_000)
        self._complete(second)
        self._make_available()
        blocked = self.client.post(
            "/me/referrals/withdraw", headers=self._auth(self.alice_token)
        )
        self.assertEqual(blocked.status_code, 409, blocked.text)

        # A third, larger commission absorbs the carry: 60 + 120 - 60 = 120.
        before = self._balance("alice")
        third = self._create_order(self.bob_token, quantity=20_000)  # fee 2400
        self._complete(third)
        self._make_available()
        payout = self.client.post(
            "/me/referrals/withdraw", headers=self._auth(self.alice_token)
        )
        self.assertEqual(payout.status_code, 200, payout.text)
        body = payout.json()
        self.assertEqual(body["paid_cents"], 120)
        self.assertEqual(body["adjustment_cents"], -60)
        self.assertEqual(self._balance("alice"), before + 120)
        self.assertIsNotNone(
            self._rows("SELECT settled_at FROM referral_adjustments")[0]["settled_at"]
        )

    # -- 6. withdrawal -----------------------------------------------------
    def test_withdraw_below_minimum_is_rejected(self) -> None:
        settings = Settings(
            database_path=self.db_path,
            embed_worker=False,
            run_scheduler=False,
            allow_url_expansion=False,
            referral_min_payout_cents=1000,
        )
        app = create_app(settings)
        with TestClient(app) as client:
            # Reuse the existing database (and users) by signing in via the API.
            login = client.post(
                "/auth/login",
                json={"identity": "alice", "password": "test-password-123"},
            )
            self.assertEqual(login.status_code, 200, login.text)
            token = login.json()["token"]

            public_id = self._create_order(
                self.client.post(
                    "/auth/login",
                    json={"identity": "bob", "password": "test-password-123"},
                ).json()["token"],
                quantity=10_000,
            )
            self._complete(public_id)
            # The API used for the order is the first app; the second reads it later.
            self._make_available()

            before = self._balance("alice")
            response = client.post(
                "/me/referrals/withdraw",
                headers={"Authorization": f"Bearer {token}"},
            )
            self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(self._balance("alice"), before)
            self.assertEqual(
                self._commissions()[0]["status"], CommissionStatus.AVAILABLE.value
            )

    def test_withdraw_moves_money_and_marks_paid_once(self) -> None:
        public_id = self._create_order(self.bob_token, quantity=10_000)
        self._complete(public_id)
        self._make_available()

        before = self._balance("alice")
        first = self.client.post(
            "/me/referrals/withdraw", headers=self._auth(self.alice_token)
        )
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["paid_cents"], 60)
        self.assertEqual(self._balance("alice"), before + 60)
        self.assertEqual(
            self._commissions()[0]["status"], CommissionStatus.PAID.value
        )
        wallet = self._rows(
            "SELECT * FROM wallet_transactions WHERE kind = 'referral_commission'"
        )
        self.assertEqual(len(wallet), 1)
        self.assertEqual(int(wallet[0]["amount_cents"]), 60)

        second = self.client.post(
            "/me/referrals/withdraw", headers=self._auth(self.alice_token)
        )
        self.assertEqual(second.status_code, 409, second.text)
        self.assertEqual(self._balance("alice"), before + 60)
        self.assertEqual(len(self._commissions()), 1)

    def test_admin_can_filter_referral_ledger(self) -> None:
        public_id = self._create_order(self.bob_token, quantity=10_000)
        self._complete(public_id)
        response = self.client.get(
            "/admin/referrals?referrer=alice&status=held",
            headers=self._auth(self.admin_token),
        )
        self.assertEqual(response.status_code, 200, response.text)
        rows = response.json()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["referrer_username"], "alice")
        self.assertEqual(rows[0]["referred_username"], "bob")
        self.assertEqual(rows[0]["amount_cents"], 60)


class ReferralLogicTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = Database(":memory:")
        self.addAsyncCleanup(self.db.close)
        await self.db.migrate()
        self.settings = Settings(
            referral_commission_bps=500,
            referral_hold_days=7,
            referral_min_payout_cents=1,
        )
        self.referrer_id = await self._user("referrer")
        self.referred_id = await self._user("referred", referred_by=self.referrer_id)

    async def _user(
        self,
        username: str,
        *,
        referred_by: int | None = None,
        explicit_id: int | None = None,
    ) -> int:
        if explicit_id is not None:
            await self.db.execute(
                "INSERT INTO users (id, public_id, username, email, password_hash,"
                " referred_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    explicit_id,
                    f"u-{username}",
                    username,
                    f"{username}@example.com",
                    "hash",
                    referred_by,
                    iso(),
                    iso(),
                ),
            )
            return explicit_id
        return await self.db.execute(
            "INSERT INTO users (public_id, username, email, password_hash,"
            " referred_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                f"u-{username}",
                username,
                f"{username}@example.com",
                "hash",
                referred_by,
                iso(),
                iso(),
            ),
        )

    async def _order(
        self, user_id: int, *, charge: int = 1200, refunded: int = 0,
        status: str = "completed", quantity: int = 10_000,
    ) -> int:
        return await self.db.execute(
            "INSERT INTO orders (public_id, platform, service_code, target_input,"
            " target_url, target_id, target_kind, quantity, user_id, charge_cents,"
            " refunded_cents, status, max_attempts, next_attempt_at, created_at,"
            " updated_at) VALUES (?, 'instagram', 'ig_followers', 'u',"
            " 'https://www.instagram.com/u/', 'u', 'profile', ?, ?, ?, ?, ?, 5, ?, ?, ?)",
            (
                uuid.uuid4().hex,
                quantity,
                user_id,
                charge,
                refunded,
                status,
                iso(),
                iso(),
                iso(),
            ),
        )

    async def _commission_for(self, order_id: int):
        async with self.db.transaction() as conn:
            await create_commission_for_order(conn, order_id, self.settings)
        return await self.db.fetchone(
            "SELECT * FROM referral_commissions WHERE order_id = ?", (order_id,)
        )

    async def test_self_referral_earns_nothing(self) -> None:
        self_id = await self._user("selfy", explicit_id=900, referred_by=900)
        order_id = await self._order(self_id)
        commission = await self._commission_for(order_id)
        self.assertIsNone(commission)
        row = await self.db.fetchone("SELECT COUNT(*) AS n FROM referral_commissions")
        self.assertEqual(int(row["n"]), 0)

    async def test_unreferred_user_earns_nothing(self) -> None:
        user_id = await self._user("plain")
        order_id = await self._order(user_id)
        self.assertIsNone(await self._commission_for(order_id))

    async def test_zero_amount_is_not_recorded(self) -> None:
        order_id = await self._order(self.referred_id, charge=1, quantity=3)
        self.assertIsNone(await self._commission_for(order_id))
        self.assertEqual(commission_amount(1, 0, 500), 0)

    async def test_held_becomes_available_after_the_hold(self) -> None:
        start = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        order_id = await self._order(self.referred_id, charge=1200)
        async with self.db.transaction() as conn:
            await create_commission_for_order(
                conn, order_id, self.settings, now=start
            )
        row = await self.db.fetchone(
            "SELECT * FROM referral_commissions WHERE order_id = ?", (order_id,)
        )
        self.assertEqual(row["status"], CommissionStatus.HELD.value)

        released = await release_due_commissions(
            self.db, now=start + timedelta(days=6)
        )
        self.assertEqual(released, 0)
        released = await release_due_commissions(
            self.db, now=start + timedelta(days=8)
        )
        self.assertEqual(released, 1)
        row = await self.db.fetchone(
            "SELECT * FROM referral_commissions WHERE order_id = ?", (order_id,)
        )
        self.assertEqual(row["status"], CommissionStatus.AVAILABLE.value)

    async def test_same_ip_recent_login_referral_is_ignored(self) -> None:
        now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        await self.db.execute(
            "UPDATE users SET last_login_at = ? WHERE id = ?",
            (iso(now - timedelta(hours=1)), self.referrer_id),
        )
        await self.db.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, expires_at, ip)"
            " VALUES ('hash', ?, ?, ?, '203.0.113.9')",
            (self.referrer_id, iso(now - timedelta(hours=1)), iso(now)),
        )
        async with self.db.transaction() as conn:
            allowed_same_ip = await signup_referral_allowed(
                conn, self.referrer_id, "203.0.113.9", now=now
            )
            allowed_other_ip = await signup_referral_allowed(
                conn, self.referrer_id, "203.0.113.10", now=now
            )
        self.assertFalse(allowed_same_ip)
        self.assertTrue(allowed_other_ip)

        # The same IP is fine again once the login is older than 24 hours.
        async with self.db.transaction() as conn:
            allowed_later = await signup_referral_allowed(
                conn,
                self.referrer_id,
                "203.0.113.9",
                now=now + timedelta(hours=25),
            )
        self.assertTrue(allowed_later)


if __name__ == "__main__":
    unittest.main()
