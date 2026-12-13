"""The website is served from the API origin, and only the public files are exposed."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings


class StaticSiteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(
            database_path=Path(self._tmp.name) / "panel.db",
            embed_worker=False,
            run_scheduler=False,
            allow_url_expansion=False,
            log_level="WARNING",
        )
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def test_home_page_is_served(self) -> None:
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("MSTAR Panel", response.text)
        self.assertIn("text/html", response.headers.get("content-type", ""))

    def test_only_the_front_end_files_are_served(self) -> None:
        for name in (
            "index.html",
            "service.html",
            "auth.html",
            "dashboard.html",
            "admin.html",
            "app.js",
            "admin.js",
            "data.js",
            "api.js",
        ):
            with self.subTest(name=name):
                response = self.client.get("/" + name)
                self.assertEqual(response.status_code, 200, f"{name}: {response.text}")
                self.assertTrue(response.content)

    def test_private_project_files_are_not_downloadable(self) -> None:
        for path in (
            "/.env",
            "/data/panel.db",
            "/app/config.py",
            "/tests/test_api.py",
            "/prompts",
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 404, f"{path}: {response.status_code}")

    def test_browsing_pages_does_not_hit_the_login_limit(self) -> None:
        for _ in range(self.settings.rate_auth_per_min + 5):
            self.assertEqual(self.client.get("/auth/me").status_code, 401)

    def test_api_routes_keep_precedence(self) -> None:
        response = self.client.get("/services")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsInstance(response.json(), list)

    def test_dashboard_uses_the_add_funds_page_not_a_deposit_modal(self) -> None:
        response = self.client.get("/dashboard.html")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn('id="depositModal"', response.text)
        self.assertIn('href="#add-funds"', response.text)

    def test_buy_page_builds_the_order_from_a_service_link_and_quantity(self) -> None:
        response = self.client.get("/service.html")
        self.assertEqual(response.status_code, 200, response.text)
        html = response.text

        # The order card offers the dashboard's fields: platform, category,
        # service, link, average completion time, quantity and charge.
        for label in ("Platform", "Category", "Service", "Link", "Average completion time", "Quantity", "Charge"):
            with self.subTest(label=label):
                self.assertIn(label, html)
        for element_id in (
            "buyPlatform",
            "buyCategoryButton",
            "buyCategoryList",
            "buyServiceButton",
            "buyServiceList",
            "buyLink",
            "buyQuantity",
            "buyCharge",
            "buyNow",
        ):
            with self.subTest(id=element_id):
                self.assertIn(f'id="{element_id}"', html)

        # Field order: platform + category, service, link, quantity, charge.
        order = [
            html.index('id="buyPlatform"'),
            html.index('id="buyCategoryButton"'),
            html.index('id="buyServiceButton"'),
            html.index('id="buyLink"'),
            html.index('id="buyQuantity"'),
            html.index('id="buyCharge"'),
            html.index('id="buyNow"'),
        ]
        self.assertEqual(order, sorted(order))

        # The fixed packages, the quality tabs and their modal are gone.
        for removed in ('id="packages"', 'id="tierTabs"', 'id="tierModal"', "data-open-tiers"):
            with self.subTest(removed=removed):
                self.assertNotIn(removed, html)

    def test_admin_js_has_no_side_drawer_functions(self) -> None:
        response = self.client.get("/admin.js")
        self.assertEqual(response.status_code, 200, response.text)
        script = response.text
        for removed in (
            "openDrawer",
            "closeDrawer",
            "openUserDrawer",
            "openOrderDrawer",
            "openPaymentDrawer",
            "openServiceDrawer",
            "openPaymentMethodDrawer",
            "saveServiceDrawer",
            "savePaymentMethodDrawer",
        ):
            with self.subTest(removed=removed):
                self.assertNotIn(removed, script)

    def test_admin_html_has_no_drawer_element(self) -> None:
        response = self.client.get("/admin.html")
        self.assertEqual(response.status_code, 200, response.text)
        html = response.text
        for removed in (
            'id="drawer"',
            'id="drawerOverlay"',
            'id="drawerTitle"',
            'id="drawerBody"',
            'id="drawerFooter"',
            "data-drawer-close",
        ):
            with self.subTest(removed=removed):
                self.assertNotIn(removed, html)


if __name__ == "__main__":
    unittest.main()
