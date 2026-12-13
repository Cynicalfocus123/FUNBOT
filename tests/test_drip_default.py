"""Drip-feed orders that omit ``interval_minutes`` use the configured default."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from tests.support import execute, fetchone, fund, signup

_ORDER_BODY = {
    "service_code": "ig_followers",
    "target": "https://www.instagram.com/some.user/",
    "quantity": 250,
}


class DripFeedDefaultTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "panel.db"
        self.settings = Settings(
            database_path=self.db_path,
            embed_worker=False,
            allow_url_expansion=False,
            log_level="WARNING",
            drip_feed_default_minutes=45,
        )
        self.app = create_app(self.settings)
        self.client = TestClient(self.app)
        self.client.__enter__()
        signup(self.client, username="alice")
        fund(self.db_path, "alice", 1_000_000)
        execute(
            self.db_path,
            "UPDATE services SET drip_feed_allowed = 1 WHERE code = ?",
            ("ig_followers",),
        )

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def create_order(self, **overrides):
        body = dict(_ORDER_BODY)
        body.update(overrides)
        return self.client.post("/orders", json=body)

    def test_runs_without_interval_use_the_default(self) -> None:
        response = self.create_order(drip_feed={"runs": 2})
        self.assertEqual(response.status_code, 202, response.text)
        body = response.json()
        self.assertEqual(body["drip_runs"], 2)
        self.assertEqual(
            body["drip_interval_minutes"],
            self.settings.drip_feed_default_minutes,
        )
        self.assertEqual(body["drip_interval_minutes"], 45)

        row = fetchone(
            self.db_path,
            "SELECT drip_interval_minutes FROM orders WHERE public_id = ?",
            (body["id"],),
        )
        self.assertIsNotNone(row)
        self.assertEqual(int(row["drip_interval_minutes"]), 45)

    def test_explicit_interval_still_wins_over_the_default(self) -> None:
        response = self.create_order(
            drip_feed={"runs": 2, "interval_minutes": 10}
        )
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(response.json()["drip_interval_minutes"], 10)


if __name__ == "__main__":
    unittest.main()
