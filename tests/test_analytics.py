"""Analytics & reports: totals, daily series, breakdowns, ops, CSV export."""

from __future__ import annotations

import asyncio
import csv
import io
import sqlite3
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.analytics.routes import _csv_cell
from app.api import create_app
from app.config import Settings
from app.db import Database
from app.util import cents_to_decimal, iso, utc_now
from tests.support import execute, fetchone, fund, signup, signup_admin, user_id

_ORDER = {
    "service_code": "ig_followers",
    "target": "https://www.instagram.com/some.user/",
    "quantity": 250,
}
# ig_followers: 120 cents / 1000 -> 250 units cost the customer 30 cents.
_CHARGE = 30
# With a provider cost of 80 cents / 1000, 250 units cost us ceil(20) = 20 cents.
_COST = 20

_ORDERS_HEADER = (
    "public_id,created_at,username,service_code,platform,status,quantity,"
    "charge_usd,refunded_usd,delivered_quantity"
)


class AnalyticsApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "panel.db"
        self.settings = Settings(
            database_path=self.db_path,
            embed_worker=False,
            allow_url_expansion=False,
            log_level="WARNING",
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
        fund(self.db_path, "alice", 1_000_000)
        self.alice_id = user_id(self.db_path, "alice")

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

    def rows(self, statement: str, params: tuple = ()):
        connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        try:
            return connection.execute(statement, params).fetchall()
        finally:
            connection.close()

    def place_order(self) -> str:
        response = self.post("alice", "/orders", json=_ORDER)
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()["id"]

    def set_service_cost(self) -> None:
        response = self.patch(
            "admin", "/admin/services/ig_followers", json={"cost_per_1000_cents": 80}
        )
        self.assertEqual(response.status_code, 200, response.text)

    def today(self) -> str:
        return utc_now().date().isoformat()

    # -- 1. summary --------------------------------------------------------
    def test_summary_totals_for_full_partial_and_refunded_orders(self) -> None:
        self.set_service_cost()
        full_id = self.place_order()
        partial_id = self.place_order()
        refunded_id = self.place_order()

        partial = self.post(
            "admin", f"/admin/orders/{partial_id}/partial", json={"delivered_quantity": 100}
        )
        self.assertEqual(partial.status_code, 200, partial.text)
        self.assertEqual(partial.json()["refunded_cents"], 18)

        cancelled = self.post("admin", f"/admin/orders/{refunded_id}/cancel")
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json()["refunded_cents"], _CHARGE)

        summary = self.get("admin", "/admin/analytics/summary")
        self.assertEqual(summary.status_code, 200, summary.text)
        body = summary.json()

        # 30 + 12 + 0 cents of revenue, cost scaled 20 + 8 + 0.
        self.assertEqual(body["orders"], 3)
        self.assertEqual(body["revenue_cents"], 42)
        self.assertEqual(body["cost_cents"], 28)
        self.assertEqual(body["profit_cents"], 14)
        self.assertEqual(body["refunds_cents"], 48)
        self.assertEqual(body["average_order_value_cents"], 14)
        self.assertEqual(body["margin_pct"], 33.33)
        self.assertEqual(body["margin_bps"], 3333)
        self.assertEqual(body["new_users"], 2)
        self.assertEqual(body["active_buyers"], 1)
        self.assertEqual(body["approved_deposits_cents"], 0)
        self.assertEqual(body["range"]["days"], 31)
        self.assertIn("from", body["range"])
        self.assertIn("to", body["range"])

        # A window that ends before the orders is empty, not an error.
        empty = self.get(
            "admin",
            "/admin/analytics/summary?from=2000-01-01&to=2000-01-31",
        )
        self.assertEqual(empty.status_code, 200, empty.text)
        self.assertEqual(empty.json()["orders"], 0)
        self.assertEqual(empty.json()["revenue_cents"], 0)
        self.assertEqual(empty.json()["margin_pct"], 0)
        self.assertEqual(empty.json()["average_order_value_cents"], 0)

        # An approved deposit is counted in the window it was decided in.
        deposit = self.post(
            "alice", "/me/deposits", json={"amount_cents": 500, "method": "bank"}
        )
        self.post("admin", f"/admin/deposits/{deposit.json()['id']}/approve")
        self.assertEqual(
            self.get("admin", "/admin/analytics/summary").json()["approved_deposits_cents"],
            500,
        )

    # -- 2. daily ----------------------------------------------------------
    def test_daily_series_fills_missing_days_with_zero(self) -> None:
        self.set_service_cost()
        self.place_order()
        partial_id = self.place_order()
        cancelled_id = self.place_order()
        self.post(
            "admin", f"/admin/orders/{partial_id}/partial", json={"delivered_quantity": 100}
        )
        self.post("admin", f"/admin/orders/{cancelled_id}/cancel")

        start = (utc_now().date() - timedelta(days=2)).isoformat()
        end = self.today()
        response = self.get(
            "admin", f"/admin/analytics/daily?from={start}&to={end}"
        )
        self.assertEqual(response.status_code, 200, response.text)
        series = response.json()
        self.assertEqual(len(series), 3)
        self.assertEqual([row["date"] for row in series], [
            (utc_now().date() - timedelta(days=2)).isoformat(),
            (utc_now().date() - timedelta(days=1)).isoformat(),
            end,
        ])

        empty = series[0]
        self.assertEqual(empty["orders"], 0)
        self.assertEqual(empty["revenue_cents"], 0)
        self.assertEqual(empty["cost_cents"], 0)
        self.assertEqual(empty["profit_cents"], 0)
        self.assertTrue(all(count == 0 for count in empty["statuses"].values()))

        today = series[-1]
        self.assertEqual(today["orders"], 3)
        self.assertEqual(today["revenue_cents"], 42)
        self.assertEqual(today["cost_cents"], 28)
        self.assertEqual(today["profit_cents"], 14)
        self.assertEqual(today["statuses"]["pending"], 1)
        self.assertEqual(today["statuses"]["partial"], 1)
        self.assertEqual(today["statuses"]["cancelled"], 1)
        self.assertEqual(today["statuses"]["completed"], 0)
        self.assertEqual(len(today["statuses"]), 9)

    # -- 3. breakdowns -----------------------------------------------------
    def test_breakdowns_by_service_platform_and_customer(self) -> None:
        self.set_service_cost()
        self.place_order()
        partial_id = self.place_order()
        self.post(
            "admin", f"/admin/orders/{partial_id}/partial", json={"delivered_quantity": 100}
        )

        services = self.get("admin", "/admin/analytics/services")
        self.assertEqual(services.status_code, 200, services.text)
        top = services.json()[0]
        self.assertEqual(top["service_code"], "ig_followers")
        self.assertEqual(top["name"], "Instagram Followers")
        self.assertEqual(top["orders"], 2)
        self.assertEqual(top["quantity"], 500)
        self.assertEqual(top["revenue_cents"], 42)
        self.assertEqual(top["cost_cents"], 28)
        self.assertEqual(top["profit_cents"], 14)
        self.assertEqual(top["refund_rate_pct"], 30.0)  # 18 refunded / 60 charged

        platforms = self.get("admin", "/admin/analytics/platforms")
        self.assertEqual(platforms.status_code, 200, platforms.text)
        self.assertEqual(platforms.json()[0]["platform"], "instagram")
        self.assertEqual(platforms.json()[0]["revenue_cents"], 42)

        customers = self.get("admin", "/admin/analytics/customers")
        self.assertEqual(customers.status_code, 200, customers.text)
        self.assertEqual(customers.json()[0]["username"], "alice")
        self.assertEqual(customers.json()[0]["spend_cents"], 42)
        self.assertEqual(customers.json()[0]["orders"], 2)
        self.assertEqual(
            customers.json()[0]["user_public_id"], fetchone(
                self.db_path, "SELECT public_id FROM users WHERE username = 'alice'"
            )["public_id"]
        )

        limited = self.get("admin", "/admin/analytics/customers?limit=1")
        self.assertEqual(len(limited.json()), 1)
        self.assertEqual(self.get("admin", "/admin/analytics/services?limit=0").status_code, 422)

    # -- 4. ops ------------------------------------------------------------
    def test_operational_health(self) -> None:
        self.set_service_cost()
        awaiting_id = self.place_order()
        dead_id = self.place_order()
        failed_id = self.place_order()
        old = iso(utc_now() - timedelta(hours=25))
        execute(
            self.db_path,
            "UPDATE orders SET status = 'awaiting', updated_at = ? WHERE public_id = ?",
            (old, awaiting_id),
        )
        execute(
            self.db_path,
            "UPDATE orders SET status = 'dead_letter' WHERE public_id = ?",
            (dead_id,),
        )
        execute(
            self.db_path,
            "UPDATE orders SET status = 'failed' WHERE public_id = ?",
            (failed_id,),
        )

        self.post(
            "alice",
            "/me/tickets",
            json={
                "subject": "Where is my order",
                "category": "order",
                "body": "Still waiting for the delivery.",
            },
        )
        self.post("alice", "/me/deposits", json={"amount_cents": 500, "method": "bank"})

        # One pending refill: complete an order on a service with a refill window.
        self.patch("admin", "/admin/services/ig_followers", json={"refill_days": 30})
        refill_order = self.place_order()
        self.post("admin", f"/admin/orders/{refill_order}/complete")
        self.post("alice", f"/me/orders/{refill_order}/refill")

        response = self.get("admin", "/admin/analytics/ops")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["awaiting_over_24h"], 1)
        self.assertEqual(body["dead_letter"], 1)
        self.assertEqual(body["failed_last_24h"], 1)
        self.assertEqual(body["open_tickets"], 1)
        self.assertEqual(body["pending_deposits"], 1)
        self.assertEqual(body["pending_refills"], 1)
        self.assertIn("generated_at", body)
        self.assertEqual([item["code"] for item in body["providers"]], ["manual"])
        self.assertIsNone(body["providers"][0]["balance_cents"])

    # -- 5. CSV export -----------------------------------------------------
    def test_csv_export_header_and_money_format(self) -> None:
        self.set_service_cost()
        self.place_order()
        start = (utc_now().date() - timedelta(days=1)).isoformat()

        response = self.get(
            "admin",
            f"/admin/analytics/export.csv?report=orders&from={start}&to={self.today()}",
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.headers["content-type"].startswith("text/csv"))
        self.assertIn("attachment", response.headers["content-disposition"])
        lines = response.text.splitlines()
        self.assertEqual(lines[0], _ORDERS_HEADER)
        self.assertEqual(len(lines), 2)
        row = next(csv.reader(io.StringIO(lines[1])))
        self.assertEqual(len(row), 10)
        self.assertEqual(row[2], "alice")
        self.assertEqual(row[3], "ig_followers")
        self.assertEqual(row[7], "0.30")  # charge as decimal dollars
        self.assertEqual(row[8], "0.00")

        daily = self.get(
            "admin", f"/admin/analytics/export.csv?report=daily&from={start}&to={self.today()}"
        )
        header = daily.text.splitlines()[0]
        self.assertTrue(header.startswith("date,orders,orders_pending,"))
        self.assertIn("orders_cancelled", header)
        self.assertTrue(header.endswith(",revenue_usd,cost_usd,profit_usd"))
        self.assertEqual(len(daily.text.splitlines()), 3)  # header + 2 days

        services = self.get(
            "admin", f"/admin/analytics/export.csv?report=services&from={start}&to={self.today()}"
        )
        self.assertIn("service_code,name,orders,quantity,revenue_usd", services.text)
        self.assertIn("ig_followers,Instagram Followers,1,250,0.30,0.20,0.10", services.text)

        wallet = self.get(
            "admin", f"/admin/analytics/export.csv?report=wallet&from={start}&to={self.today()}"
        )
        self.assertTrue(wallet.text.startswith("id,created_at,username,kind,amount_usd,"))
        self.assertIn("order_charge", wallet.text)

        self.assertEqual(
            self.get("admin", "/admin/analytics/export.csv?report=nope").status_code, 422
        )

    def test_csv_export_escapes_formula_cells(self) -> None:
        # A note that a spreadsheet would execute, and a negative amount.
        execute(
            self.db_path,
            "INSERT INTO wallet_transactions (user_id, kind, amount_cents,"
            " balance_after_cents, note, created_at) VALUES (?, 'admin_debit', -500,"
            " 999500, '=cmd|\" /C calc\"!A0', ?)",
            (self.alice_id, iso()),
        )
        execute(
            self.db_path,
            "INSERT INTO wallet_transactions (user_id, kind, amount_cents,"
            " balance_after_cents, note, created_at) VALUES (?, 'deposit', 100,"
            " 999600, '@SUM(1+1)', ?)",
            (self.alice_id, iso()),
        )
        response = self.get("admin", "/admin/analytics/export.csv?report=wallet")
        self.assertEqual(response.status_code, 200, response.text)
        text = response.text
        self.assertIn("'=cmd", text)
        self.assertIn("'@SUM(1+1)", text)
        self.assertIn("'-5.00", text)  # negative money is defused too
        for line in text.splitlines()[1:]:
            for cell in next(csv.reader(io.StringIO(line))):
                self.assertFalse(
                    cell.startswith(("=", "+", "-", "@")),
                    f"unescaped formula cell: {cell!r} in {line!r}",
                )

        # The escaping helper covers every dangerous first character.
        for raw in ("=1+1", "+1", "-1", "@x"):
            self.assertEqual(_csv_cell(raw), "'" + raw)
        self.assertEqual(_csv_cell("plain"), "plain")
        self.assertEqual(_csv_cell(None), "")
        self.assertEqual(_csv_cell(7), "7")

    def test_cents_to_decimal(self) -> None:
        self.assertEqual(cents_to_decimal(0), "0.00")
        self.assertEqual(cents_to_decimal(5), "0.05")
        self.assertEqual(cents_to_decimal(30), "0.30")
        self.assertEqual(cents_to_decimal(123456), "1234.56")
        self.assertEqual(cents_to_decimal(-5), "-0.05")
        self.assertEqual(cents_to_decimal(-123456), "-1234.56")

    # -- access control ----------------------------------------------------
    def test_non_admin_gets_403(self) -> None:
        for path in (
            "/admin/analytics/summary",
            "/admin/analytics/daily",
            "/admin/analytics/services",
            "/admin/analytics/platforms",
            "/admin/analytics/customers",
            "/admin/analytics/ops",
            "/admin/analytics/export.csv?report=orders",
        ):
            self.assertEqual(self.get("alice", path).status_code, 403, path)
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/admin/analytics/summary").status_code, 401)
        self.assertEqual(self.get("admin", "/admin/analytics/summary").status_code, 200)

    # -- range limits ------------------------------------------------------
    def test_range_longer_than_366_days_is_400(self) -> None:
        too_long = "?from=2020-01-01&to=2026-01-01"
        for path in (
            "/admin/analytics/export.csv" + too_long + "&report=orders",
            "/admin/analytics/summary" + too_long,
            "/admin/analytics/daily" + too_long,
            "/admin/analytics/services" + too_long,
        ):
            response = self.get("admin", path)
            self.assertEqual(response.status_code, 400, f"{path}: {response.text}")
            self.assertIn("366", response.json()["detail"])

        # A year is fine.
        ok = self.get("admin", "/admin/analytics/summary?from=2025-01-01&to=2025-12-31")
        self.assertEqual(ok.status_code, 200, ok.text)

        inverted = self.get("admin", "/admin/analytics/summary?from=2026-01-02&to=2026-01-01")
        self.assertEqual(inverted.status_code, 422, inverted.text)
        bad_date = self.get("admin", "/admin/analytics/summary?from=not-a-date")
        self.assertEqual(bad_date.status_code, 422, bad_date.text)

    # -- 6. performance ----------------------------------------------------
    def test_summary_over_twenty_thousand_orders(self) -> None:
        count = 20_000
        asyncio.run(self._bulk_orders(count))

        indexes = {row["name"] for row in self.rows("PRAGMA index_list(orders)")}
        for name in (
            "ix_orders_created_at",
            "ix_orders_status_created",
            "ix_orders_status_updated",
        ):
            self.assertIn(name, indexes)

        start = iso(utc_now() - timedelta(hours=1))
        end = iso(utc_now() + timedelta(hours=1))
        response = self.get(
            "admin", "/admin/analytics/summary", params={"from": start, "to": end}
        )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["orders"], count)
        self.assertEqual(body["revenue_cents"], count * 100)
        self.assertEqual(body["cost_cents"], count * 40)
        self.assertEqual(body["profit_cents"], count * 60)
        self.assertEqual(body["margin_pct"], 60.0)
        self.assertEqual(body["average_order_value_cents"], 100)
        self.assertEqual(body["active_buyers"], 1)
        self.assertEqual(body["refunds_cents"], 0)

        # The daily roll-up sees the same volume in one bucket.
        daily = self.get(
            "admin", "/admin/analytics/daily", params={"from": start, "to": end}
        )
        self.assertEqual(daily.status_code, 200, daily.text)
        self.assertEqual(sum(row["orders"] for row in daily.json()), count)

        # The export streams every row (header + one line per order).
        export = self.get(
            "admin",
            "/admin/analytics/export.csv",
            params={"report": "orders", "from": start, "to": end},
        )
        self.assertEqual(export.status_code, 200, export.text)
        self.assertEqual(len(export.text.splitlines()), count + 1)

    async def _bulk_orders(self, count: int) -> None:
        db = Database(str(self.db_path))
        await db.connect()
        try:
            now = iso(utc_now())
            rows = [
                (
                    f"bulk-{index:06d}", "instagram", "ig_followers",
                    "https://www.instagram.com/bulk/",
                    "https://www.instagram.com/bulk/", "bulk", "profile",
                    100, "completed", 0, 0, 5, now, now, now, self.alice_id,
                    100, 0, 40,
                )
                for index in range(count)
            ]
            async with db.transaction() as conn:
                await conn.executemany(
                    "INSERT INTO orders (public_id, platform, service_code,"
                    " target_input, target_url, target_id, target_kind, quantity,"
                    " status, priority, attempts, max_attempts, next_attempt_at,"
                    " created_at, updated_at, user_id, charge_cents,"
                    " refunded_cents, cost_cents)"
                    " VALUES (" + ", ".join("?" for _ in range(19)) + ")",
                    rows,
                )
        finally:
            await db.close()


if __name__ == "__main__":
    unittest.main()
