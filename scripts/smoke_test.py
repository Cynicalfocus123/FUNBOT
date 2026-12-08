"""Live smoke test against a running panel instance.

    python scripts/smoke_test.py [--base-url http://127.0.0.1:8123]

Exercises the public surface end to end and exits non-zero on the first
unexpected result. Safe to run repeatedly: the idempotency key is unique per
run, so each invocation creates exactly one order.
"""

from __future__ import annotations

import argparse
import sys
import time
import uuid

import httpx


def check(condition: bool, label: str) -> None:
    status = "ok" if condition else "FAIL"
    print(f"[{status}] {label}")
    if not condition:
        raise SystemExit(1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8123")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")

    with httpx.Client(base_url=base, timeout=15.0) as client:
        health = client.get("/healthz")
        check(health.status_code == 200, "health endpoint responds")
        check(health.json()["status"] == "ok", "health reports ok")

        services = client.get("/services").json()
        check(len(services) >= 1, f"catalog seeded ({len(services)} services)")

        key = f"smoke-{uuid.uuid4().hex[:12]}"
        payload = {
            "service_code": "ig_followers",
            "target": "https://www.instagram.com/some.user/?igshid=tracking-noise",
            "quantity": 250,
            "external_ref": "smoke-1",
        }
        created = client.post("/orders", json=payload, headers={"Idempotency-Key": key})
        check(created.status_code == 202, f"order accepted (HTTP {created.status_code})")
        order = created.json()
        check(order["target_id"] == "some.user", "tracking parameters stripped")
        check(order["status"] == "pending", "order starts pending")

        replay = client.post("/orders", json=payload, headers={"Idempotency-Key": key})
        check(replay.status_code == 200, "replay returns 200")
        check(replay.json()["id"] == order["id"], "replay returns the same order")

        deadline = time.monotonic() + 15
        state = order
        while time.monotonic() < deadline and state["status"] == "pending":
            time.sleep(0.2)
            state = client.get(f"/orders/{order['id']}").json()
        check(state["status"] == "awaiting", f"worker moved order to {state['status']}")
        check(state["attempts"] == 1, "attempt counter incremented once")

        events = client.get(f"/orders/{order['id']}/events").json()
        kinds = [event["kind"] for event in events]
        check(kinds[0] == "created", "audit trail starts with created")
        check("claimed" in kinds, "audit trail records the claim")

        done = client.post(f"/orders/{order['id']}/complete")
        check(done.status_code == 200, "operator completion accepted")
        check(done.json()["status"] == "completed", "order is completed")

        bad = client.post(
            "/orders",
            json={
                "service_code": "ig_followers",
                "target": "https://www.instagram.com/p/CabcDEF1234/",
                "quantity": 100,
            },
        )
        check(bad.status_code == 422, "profile service rejects a post link")

        garbage = client.post(
            "/orders",
            json={
                "service_code": "ig_followers",
                "target": "definitely not a link",
                "quantity": 100,
            },
        )
        check(garbage.status_code == 422, "unparseable target rejected")

        stats = client.get("/stats").json()
        check(stats["orders"].get("completed", 0) >= 1, "stats count completed orders")

    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
