"""Pricing engine and catalog behaviour (role prices, bulk, drip, refills)."""

from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from app.models import Platform, Role, Service, TargetKind
from app.pricing import quote
from app.util import iso, utc_now
from tests.support import execute, fetchone, fund, promote, signup

_ORDER_BODY = {
    "service_code": "ig_followers",
    "target": "https://www.instagram.com/some.user/",
    "quantity": 250,
}


def make_service(
    *,
    price: int = 1000,
    cost: int = 500,
    code: str = "s1",
    min_quantity: int = 1,
    max_quantity: int = 1_000_000,
    drip_feed_allowed: bool = False,
    refill_days: int = 0,
) -> Service:
    return Service(
        code=code,
        platform=Platform.INSTAGRAM,
        target_kind=TargetKind.PROFILE,
        name="Test Service",
        description="",
        min_quantity=min_quantity,
        max_quantity=max_quantity,
        price_per_1000_cents=price,
        provider_code="manual",
        cost_per_1000_cents=cost,
        drip_feed_allowed=drip_feed_allowed,
        refill_days=refill_days,
    )


def rule(**overrides) -> dict:
    data = {
        "id": 0,
        "service_code": None,
        "role": None,
        "min_quantity": 0,
        "discount_bps": 0,
        "enabled": 1,
    }
    data.update(overrides)
    return data


class PricingEngineTests(unittest.TestCase):
    def test_base_price_and_rounding(self) -> None:
        service = make_service(price=1000, cost=500)
        quote_ = quote(service, 1000, Role.CUSTOMER)
        self.assertEqual(quote_.unit_price_per_1000_cents, 1000)
        self.assertEqual(quote_.discount_bps, 0)
        self.assertEqual(quote_.charge_cents, 1000)
        self.assertEqual(quote_.cost_cents, 500)
        self.assertEqual(quote_.profit_cents, 500)

        cheap = make_service(price=120, cost=40)
        self.assertEqual(quote(cheap, 250, Role.CUSTOMER).charge_cents, 30)

    def test_reseller_discount(self) -> None:
        service = make_service()
        reseller = rule(id=1, role="reseller", discount_bps=1000)
        priced = quote(service, 1000, Role.RESELLER, rules=[reseller])
        self.assertEqual(priced.discount_bps, 1000)
        self.assertEqual(priced.unit_price_per_1000_cents, 900)
        self.assertEqual(priced.charge_cents, 900)

        customer = quote(service, 1000, Role.CUSTOMER, rules=[reseller])
        self.assertEqual(customer.discount_bps, 0)
        self.assertEqual(customer.charge_cents, 1000)

    def test_bulk_discount_by_quantity(self) -> None:
        service = make_service()
        bulk = rule(id=1, min_quantity=5000, discount_bps=500)
        below = quote(service, 4999, Role.CUSTOMER, rules=[bulk])
        at = quote(service, 5000, Role.CUSTOMER, rules=[bulk])
        self.assertEqual(below.discount_bps, 0)
        self.assertEqual(below.charge_cents, 4999)
        self.assertEqual(at.discount_bps, 500)
        self.assertEqual(at.charge_cents, 4750)

    def test_most_specific_rule_wins(self) -> None:
        service = make_service()
        global_role = rule(id=1, role="customer", discount_bps=500)
        service_only = rule(id=2, service_code="s1", discount_bps=900)
        # Service specificity outranks role specificity.
        won = quote(service, 1000, Role.CUSTOMER, rules=[global_role, service_only])
        self.assertEqual(won.discount_bps, 900)

        service_role = rule(id=3, service_code="s1", role="customer", discount_bps=1200)
        won = quote(service, 1000, Role.CUSTOMER, rules=[global_role, service_only, service_role])
        self.assertEqual(won.discount_bps, 1200)

        # Highest qualifying min_quantity breaks a tie.
        small = rule(id=4, service_code="s1", role="customer", min_quantity=100, discount_bps=300)
        big = rule(id=5, service_code="s1", role="customer", min_quantity=1000, discount_bps=700)
        won = quote(service, 1000, Role.CUSTOMER, rules=[small, big])
        self.assertEqual(won.discount_bps, 700)
        self.assertEqual(won.charge_cents, 930)

    def test_discount_is_capped_at_cost(self) -> None:
        service = make_service(price=1000, cost=900)
        aggressive = rule(id=1, discount_bps=5000)
        with self.assertLogs("panel.pricing", level="WARNING"):
            priced = quote(service, 1000, Role.CUSTOMER, rules=[aggressive])
        self.assertEqual(priced.discount_bps, 1000)  # capped from 50% to 10%
        self.assertEqual(priced.charge_cents, 900)
        self.assertEqual(priced.profit_cents, 0)


class PricingApiTests(unittest.TestCase):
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
        signup(self.client, username="alice")
        fund(self.db_path, "alice", 1_000_000)

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def balance(self) -> int:
        row = fetchone(
            self.db_path,
            "SELECT balance_cents FROM users WHERE username = ?",
            ("alice",),
        )
        assert row is not None
        return int(row["balance_cents"])

    def add_rule(self, **overrides) -> None:
        data = rule(**overrides)
        execute(
            self.db_path,
            "INSERT INTO price_rules (service_code, role, min_quantity, discount_bps,"
            " enabled, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                data["service_code"],
                data["role"],
                data["min_quantity"],
                data["discount_bps"],
                data["enabled"],
                iso(),
            ),
        )

    def set_role(self, role: str) -> None:
        execute(
            self.db_path,
            "UPDATE users SET role = ? WHERE username = ?",
            (role, "alice"),
        )

    def create_order(self, **overrides):
        body = dict(_ORDER_BODY)
        body.update(overrides)
        return self.client.post("/orders", json=body)

    def test_reseller_price_is_used_when_ordering(self) -> None:
        self.set_role("reseller")
        self.add_rule(role="reseller", discount_bps=1000)

        catalog = {s["code"]: s for s in self.client.get("/services").json()}
        self.assertEqual(catalog["ig_followers"]["price_per_1000_cents"], 108)

        before = self.balance()
        response = self.create_order()
        self.assertEqual(response.status_code, 202, response.text)
        body = response.json()
        self.assertEqual(body["charge_cents"], 27)  # ceil(108 * 250 / 1000)
        self.assertEqual(self.balance(), before - 27)

        quoted = self.client.get("/services/ig_followers/quote?quantity=250").json()
        self.assertEqual(quoted["unit_price_per_1000_cents"], 108)
        self.assertEqual(quoted["discount_bps"], 1000)
        self.assertEqual(quoted["charge_cents"], 27)

    def test_bulk_discount_applies_by_quantity(self) -> None:
        self.add_rule(min_quantity=1000, discount_bps=1000)
        small = self.create_order(quantity=250)
        large = self.create_order(quantity=1000)
        self.assertEqual(small.status_code, 202, small.text)
        self.assertEqual(large.status_code, 202, large.text)
        self.assertEqual(small.json()["charge_cents"], 30)
        self.assertEqual(large.json()["charge_cents"], 108)  # 108 per 1000

    def test_cost_hidden_from_customers(self) -> None:
        catalog = self.client.get("/services").json()
        self.assertTrue(catalog)
        for item in catalog:
            self.assertNotIn("cost_per_1000_cents", item)

        quoted = self.client.get("/services/ig_followers/quote?quantity=100").json()
        self.assertNotIn("cost_cents", quoted)
        self.assertNotIn("profit_cents", quoted)

        promote(self.db_path, "alice")
        admin_catalog = self.client.get("/services").json()
        self.assertTrue(all("cost_per_1000_cents" in item for item in admin_catalog))
        admin_quote = self.client.get("/services/ig_followers/quote?quantity=100").json()
        self.assertIn("cost_cents", admin_quote)
        self.assertIn("profit_cents", admin_quote)

    def test_drip_feed_validation(self) -> None:
        disabled = self.create_order(
            drip_feed={"runs": 2, "interval_minutes": 10}
        )
        self.assertEqual(disabled.status_code, 422, disabled.text)

        execute(
            self.db_path,
            "UPDATE services SET drip_feed_allowed = 1 WHERE code = ?",
            ("ig_followers",),
        )
        self.assertEqual(
            self.create_order(drip_feed={"runs": 1, "interval_minutes": 10}).status_code,
            422,
        )
        self.assertEqual(
            self.create_order(drip_feed={"runs": 2, "interval_minutes": 4}).status_code,
            422,
        )
        self.assertEqual(
            self.create_order(
                quantity=150, drip_feed={"runs": 2, "interval_minutes": 10}
            ).status_code,
            422,
        )

        accepted = self.create_order(
            drip_feed={"runs": 2, "interval_minutes": 10}
        )
        self.assertEqual(accepted.status_code, 202, accepted.text)
        self.assertEqual(accepted.json()["drip_runs"], 2)
        self.assertEqual(accepted.json()["drip_interval_minutes"], 10)
        self.assertEqual(accepted.json()["charge_cents"], 30)

    def _make_completed_order(self, completed_at: str) -> str:
        created = self.create_order()
        self.assertEqual(created.status_code, 202, created.text)
        public_id = created.json()["id"]
        execute(
            self.db_path,
            "UPDATE orders SET status = 'completed', completed_at = ? WHERE public_id = ?",
            (completed_at, public_id),
        )
        return public_id

    def test_refill_rules(self) -> None:
        now = iso()

        # No refill guarantee on the service.
        no_guarantee = self._make_completed_order(now)
        self.assertEqual(
            self.client.post(f"/me/orders/{no_guarantee}/refill").status_code, 409
        )

        execute(
            self.db_path,
            "UPDATE services SET refill_days = 30 WHERE code = ?",
            ("ig_followers",),
        )

        # Pending order is not eligible.
        pending = self.create_order().json()["id"]
        self.assertEqual(
            self.client.post(f"/me/orders/{pending}/refill").status_code, 409
        )

        # Completed inside the window works, once.
        completed = self._make_completed_order(iso(utc_now() - timedelta(days=2)))
        first = self.client.post(f"/me/orders/{completed}/refill")
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(first.json()["status"], "pending")
        self.assertEqual(first.json()["order_id"], completed)
        self.assertEqual(
            self.client.post(f"/me/orders/{completed}/refill").status_code, 409
        )

        # Outside the window is refused.
        old = self._make_completed_order(iso(utc_now() - timedelta(days=40)))
        self.assertEqual(self.client.post(f"/me/orders/{old}/refill").status_code, 409)

    def test_catalog_filters_and_fields(self) -> None:
        execute(
            self.db_path,
            "INSERT INTO categories (platform, name, sort_order, enabled, created_at)"
            " VALUES ('instagram', 'Instagram', 0, 1, ?)",
            (iso(),),
        )
        category = fetchone(
            self.db_path,
            "SELECT id FROM categories WHERE platform = 'instagram' AND name = 'Instagram'",
        )
        execute(
            self.db_path,
            "UPDATE services SET category_id = ?, tier = 'premium',"
            " start_time_text = '0-2 hours', tags = 'guaranteed,instant'"
            " WHERE code = 'ig_followers'",
            (category["id"],),
        )

        by_platform = self.client.get("/services?platform=instagram").json()
        self.assertTrue(by_platform)
        self.assertTrue(all(s["platform"] == "instagram" for s in by_platform))

        by_category = self.client.get(
            f"/services?category_id={category['id']}"
        ).json()
        self.assertEqual([s["code"] for s in by_category], ["ig_followers"])

        by_tag = self.client.get("/services?tag=instant").json()
        self.assertEqual([s["code"] for s in by_tag], ["ig_followers"])

        service = by_category[0]
        self.assertEqual(service["category_name"], "Instagram")
        self.assertEqual(service["tier"], "premium")
        self.assertEqual(service["start_time_text"], "0-2 hours")
        self.assertEqual(service["refill_days"], 0)
        self.assertTrue(service["cancel_allowed"])
        self.assertFalse(service["drip_feed_allowed"])
        self.assertIsNotNone(service["public_id"])

        by_public_id = self.client.get(
            f"/services?search={service['public_id']}"
        ).json()
        self.assertEqual([s["code"] for s in by_public_id], ["ig_followers"])

        by_name = self.client.get("/services?search=Instagram Followers").json()
        self.assertEqual([s["code"] for s in by_name], ["ig_followers"])


if __name__ == "__main__":
    unittest.main()
