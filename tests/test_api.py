"""End-to-end API test: intake -> resolver -> worker -> awaiting -> complete."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from tests.support import signup_admin


class ApiFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(
            database_path=Path(self._tmp.name) / "panel.db",
            embed_worker=True,
            worker_concurrency=2,
            poll_interval_seconds=0.02,
            allow_url_expansion=False,
            log_level="WARNING",
        )
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        # Orders require a logged-in, funded user; GET /orders needs admin.
        signup_admin(self.client, self.settings.database_path)

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def _wait_for_status(self, public_id: str, expected: str, timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        last: dict = {}
        while time.monotonic() < deadline:
            response = self.client.get(f"/orders/{public_id}")
            self.assertEqual(response.status_code, 200)
            last = response.json()
            if last["status"] == expected:
                return last
            time.sleep(0.05)
        self.fail(f"order {public_id} never reached {expected!r}; last={last}")

    def test_catalog_is_seeded(self) -> None:
        response = self.client.get("/services")
        self.assertEqual(response.status_code, 200)
        codes = {item["code"] for item in response.json()}
        self.assertIn("ig_followers", codes)
        self.assertIn("tt_views", codes)

    def test_happy_path_manual_fulfilment(self) -> None:
        response = self.client.post(
            "/orders",
            json={
                "service_code": "ig_followers",
                "target": "https://www.instagram.com/some.user/",
                "quantity": 250,
                "external_ref": "client-42",
            },
            headers={"Idempotency-Key": "idem-1"},
        )
        self.assertEqual(response.status_code, 202, response.text)
        body = response.json()
        self.assertEqual(body["platform"], "instagram")
        self.assertEqual(body["target_id"], "some.user")

        # Retrying with the same key returns the same order, not a duplicate.
        again = self.client.post(
            "/orders",
            json={
                "service_code": "ig_followers",
                "target": "https://www.instagram.com/some.user/",
                "quantity": 250,
            },
            headers={"Idempotency-Key": "idem-1"},
        )
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(again.json()["id"], body["id"])

        awaiting = self._wait_for_status(body["id"], "awaiting")
        self.assertEqual(awaiting["attempts"], 1)
        self.assertIsNotNone(awaiting["provider_ref"])

        completed = self.client.post(f"/orders/{body['id']}/complete")
        self.assertEqual(completed.status_code, 200, completed.text)
        self.assertEqual(completed.json()["status"], "completed")

        events = self.client.get(f"/orders/{body['id']}/events").json()
        kinds = [event["kind"] for event in events]
        self.assertEqual(kinds[0], "created")
        self.assertIn("provider_accepted", kinds)
        self.assertIn("completed", kinds)

    def test_rejects_wrong_target_kind(self) -> None:
        response = self.client.post(
            "/orders",
            json={
                "service_code": "ig_followers",  # expects a profile
                "target": "https://www.instagram.com/p/CabcDEF1234/",
                "quantity": 100,
            },
        )
        self.assertEqual(response.status_code, 422)

    def test_rejects_unparseable_target(self) -> None:
        response = self.client.post(
            "/orders",
            json={
                "service_code": "ig_followers",
                "target": "not a link at all",
                "quantity": 100,
            },
        )
        self.assertEqual(response.status_code, 422)

    def test_rejects_quantity_outside_bounds(self) -> None:
        response = self.client.post(
            "/orders",
            json={
                "service_code": "ig_followers",
                "target": "https://www.instagram.com/some.user/",
                "quantity": 1,
            },
        )
        self.assertEqual(response.status_code, 422)

    def test_unknown_service(self) -> None:
        response = self.client.post(
            "/orders",
            json={
                "service_code": "nope",
                "target": "https://www.instagram.com/some.user/",
                "quantity": 100,
            },
        )
        self.assertEqual(response.status_code, 404)

    def test_cancel_pending_order(self) -> None:
        # Cancel immediately; with a slow poll interval the order is still pending.
        settings = Settings(
            database_path=Path(self._tmp.name) / "cancel.db",
            embed_worker=False,
            allow_url_expansion=False,
        )
        app = create_app(settings)
        with TestClient(app) as client:
            signup_admin(client, settings.database_path)
            created = client.post(
                "/orders",
                json={
                    "service_code": "yt_likes",
                    "target": "https://youtu.be/dQw4w9WgXcQ",
                    "quantity": 100,
                },
            )
            self.assertEqual(created.status_code, 202, created.text)
            public_id = created.json()["id"]
            cancelled = client.post(f"/orders/{public_id}/cancel")
            self.assertEqual(cancelled.status_code, 200)
            self.assertEqual(cancelled.json()["status"], "cancelled")
            # Cancelling twice is a conflict, not a crash.
            self.assertEqual(client.post(f"/orders/{public_id}/cancel").status_code, 409)

    def test_stats_reports_counts(self) -> None:
        self.client.post(
            "/orders",
            json={
                "service_code": "tt_views",
                "target": "https://www.tiktok.com/@creator/video/7301234567890123456",
                "quantity": 1000,
            },
        )
        response = self.client.get("/stats")
        self.assertEqual(response.status_code, 200)
        self.assertIn("orders", response.json())


if __name__ == "__main__":
    unittest.main()
