"""Admin fulfilment control: status / start / stop / dispatch endpoints."""

from __future__ import annotations

import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from tests.support import signup_admin


def _place(client: TestClient) -> dict:
    response = client.post(
        "/orders",
        json={
            "service_code": "ig_followers",
            "target": "https://www.instagram.com/some.user/",
            "quantity": 250,
        },
    )
    assert response.status_code == 202, response.text
    return response.json()


def _settings(tmp: Path, embed_worker: bool) -> Settings:
    return Settings(
        database_path=tmp / "panel.db",
        embed_worker=embed_worker,
        worker_concurrency=2,
        poll_interval_seconds=0.05,
        provider_pace_seconds=0.25,
        provider_pace_jitter_seconds=0.0,
        allow_url_expansion=False,
        log_level="WARNING",
    )


def _audit_actions(db_path: Path) -> list[str]:
    """Operator control rows written for ``entity_type = fulfilment``."""
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT action FROM audit_log WHERE entity_type = 'fulfilment' ORDER BY id"
        ).fetchall()
        return [str(row[0]) for row in rows]
    finally:
        conn.close()


class FulfilmentControlTests(unittest.TestCase):
    """Start/stop from the admin side, including restart after a stop."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.settings = _settings(Path(self._tmp.name), embed_worker=True)
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        signup_admin(self.client, self.settings.database_path)

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def _status(self) -> dict:
        response = self.client.get("/admin/fulfilment/status")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_status_reports_the_live_pool(self):
        body = self._status()
        self.assertTrue(body["running"])
        self.assertEqual(body["workers"], 2)
        # registry.codes() lists provider adapters; the catalog maps services to them.
        self.assertIn("manual", body["adapters"])
        self.assertEqual(body["provider_pace_seconds"], 0.25)
        self.assertEqual(body["poll_interval_seconds"], 0.05)
        self.assertIsInstance(body["queue"]["orders"], dict)

    def test_status_without_a_pool_is_503(self):
        self.app.state.worker = None
        response = self.client.get("/admin/fulfilment/status")
        self.assertEqual(response.status_code, 503, response.text)

    def test_stop_and_restart_from_the_admin_side(self):
        stopped = self.client.post("/admin/fulfilment/stop").json()
        self.assertFalse(stopped["running"])
        self.assertFalse(self._status()["running"])
        self.assertEqual(_audit_actions(self.settings.database_path), ["fulfilment.stop"])

        order = _place(self.client)
        time.sleep(0.3)
        current = self.client.get(f"/orders/{order['id']}").json()
        # Nothing claims orders while the pool is down.
        self.assertEqual(current["status"], "pending")

        started = self.client.post("/admin/fulfilment/start").json()
        self.assertTrue(started["running"])
        self.assertTrue(self._status()["running"])
        self.assertEqual(
            _audit_actions(self.settings.database_path),
            ["fulfilment.stop", "fulfilment.start"],
        )

        deadline = time.monotonic() + 5.0
        status_value = current["status"]
        while time.monotonic() < deadline:
            entry = self.client.get(f"/orders/{order['id']}").json()
            status_value = entry["status"]
            if status_value != "pending":
                break
            time.sleep(0.1)
        self.assertNotEqual(status_value, "pending")

    def test_start_while_running_is_a_noop(self):
        again = self.client.post("/admin/fulfilment/start").json()
        self.assertTrue(again["running"])
        self.assertIn("already", again["message"])
        self.assertEqual(_audit_actions(self.settings.database_path), ["fulfilment.start"])


class FulfilmentDispatchTests(unittest.TestCase):
    """Dispatch makes future-scheduled pending orders due immediately."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.settings = _settings(Path(self._tmp.name), embed_worker=False)
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        signup_admin(self.client, self.settings.database_path)

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def _schedule_next_year(self, public_id: str) -> None:
        conn = sqlite3.connect(self.settings.database_path)
        try:
            cur = conn.execute(
                "UPDATE orders SET next_attempt_at = ? WHERE public_id = ?",
                ("2030-01-01T00:00:00Z", public_id),
            )
            self.assertEqual(cur.rowcount, 1)
            conn.commit()
        finally:
            conn.close()

    def test_dispatch_kicks_scheduled_orders(self):
        order = _place(self.client)
        public_id = order["id"]
        self._schedule_next_year(public_id)

        result = self.client.post(
            "/admin/fulfilment/dispatch", json={"limit": 50}
        ).json()
        self.assertEqual(result["kicked"], 1)
        self.assertIn(public_id, result["order_public_ids"])
        self.assertEqual(_audit_actions(self.settings.database_path), ["fulfilment.dispatch"])

        events = self.client.get(f"/orders/{public_id}/events").json()
        kinds = [event["kind"] for event in events]
        self.assertIn("retry_scheduled", kinds)

        # Nothing left to kick: the order is due again.
        again = self.client.post(
            "/admin/fulfilment/dispatch", json={"limit": 50}
        ).json()
        self.assertEqual(again["kicked"], 0)
        # A dispatch with nothing to kick is still an operator action.
        self.assertEqual(
            _audit_actions(self.settings.database_path),
            ["fulfilment.dispatch", "fulfilment.dispatch"],
        )

    def test_dispatch_targets_one_order(self):
        first = _place(self.client)
        second = _place(self.client)
        for body in (first, second):
            self._schedule_next_year(body["id"])

        result = self.client.post(
            "/admin/fulfilment/dispatch",
            json={"order_public_id": second["id"]},
        ).json()
        self.assertEqual(result["kicked"], 1)
        self.assertIn(second["id"], result["order_public_ids"])

    def test_dispatch_rejects_unknown_and_non_pending_orders(self):
        missing = self.client.post(
            "/admin/fulfilment/dispatch", json={"order_public_id": "missing"}
        )
        self.assertEqual(missing.status_code, 404, missing.text)

        order = _place(self.client)
        conn = sqlite3.connect(self.settings.database_path)
        try:
            conn.execute(
                "UPDATE orders SET status = 'completed' WHERE public_id = ?",
                (order["id"],),
            )
            conn.commit()
        finally:
            conn.close()

        rejected = self.client.post(
            "/admin/fulfilment/dispatch",
            json={"order_public_id": order["id"]},
        )
        self.assertEqual(rejected.status_code, 409, rejected.text)
