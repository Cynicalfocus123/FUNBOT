"""Authentication: sign up, log in, sessions, roles and throttling."""

from __future__ import annotations

import asyncio
import base64
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api import create_app
from app.auth.passwords import hash_password, verify_password
from app.auth.throttle import LoginThrottle
from app.config import Settings
from app.db import Database

PASSWORD = "correct horse battery staple"
_ORDER_BODY = {
    "service_code": "ig_followers",
    "target": "https://www.instagram.com/some.user/",
    "quantity": 250,
}


def signup_payload(**overrides) -> dict:
    payload = {
        "username": "alice",
        "email": "alice@example.com",
        "password": PASSWORD,
        "accept_terms": True,
    }
    payload.update(overrides)
    return payload


class AuthApiTestCase(unittest.TestCase):
    """Fresh app + database for every test."""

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

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def signup(self, **overrides):
        return self.client.post("/auth/signup", json=signup_payload(**overrides))

    def sql(self, statement: str, params: tuple = ()) -> None:
        connection = sqlite3.connect(str(self.db_path))
        try:
            connection.execute(statement, params)
            connection.commit()
        finally:
            connection.close()

    def fetch(self, statement: str, params: tuple = ()):
        connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        try:
            return connection.execute(statement, params).fetchone()
        finally:
            connection.close()


class SignupTests(AuthApiTestCase):
    def test_signup_returns_user_and_sets_session_cookie(self) -> None:
        response = self.signup()
        self.assertEqual(response.status_code, 201, response.text)

        body = response.json()
        self.assertIn("token", body)
        self.assertTrue(body["token"])
        user = body["user"]
        self.assertEqual(user["username"], "alice")
        self.assertEqual(user["email"], "alice@example.com")
        self.assertEqual(user["role"], "customer")
        self.assertEqual(user["status"], "active")
        self.assertEqual(user["balance_cents"], 0)
        self.assertEqual(len(user["referral_code"]), 8)
        self.assertTrue(user["id"])
        self.assertNotIn("password", user)
        self.assertNotIn("password_hash", user)
        self.assertNotIn("scrypt$", response.text)

        stored = self.fetch("SELECT password_hash FROM users WHERE username = ?", ("alice",))
        self.assertTrue(stored["password_hash"].startswith("scrypt$"))
        self.assertNotEqual(stored["password_hash"], PASSWORD)

        cookie = response.headers.get("set-cookie", "")
        lowered = cookie.lower()
        self.assertIn("smm_session=", lowered)
        self.assertIn("httponly", lowered)
        self.assertIn("samesite=lax", lowered)
        self.assertIn("path=/", lowered)
        self.assertIn("max-age=604800", lowered)  # 168 h default
        self.assertNotIn("; secure", lowered)

    def test_duplicate_username_is_case_insensitive(self) -> None:
        self.assertEqual(self.signup().status_code, 201)
        again = self.signup(username="ALICE", email="other@example.com")
        self.assertEqual(again.status_code, 409, again.text)
        self.assertIn("username", again.json()["detail"].lower())

    def test_duplicate_email_is_case_insensitive(self) -> None:
        self.assertEqual(self.signup().status_code, 201)
        again = self.signup(username="bob", email="ALICE@EXAMPLE.COM")
        self.assertEqual(again.status_code, 409, again.text)
        self.assertIn("email", again.json()["detail"].lower())

    def test_terms_must_be_accepted(self) -> None:
        rejected = self.signup(accept_terms=False)
        self.assertEqual(rejected.status_code, 422, rejected.text)

        missing = self.client.post(
            "/auth/signup",
            json={"username": "bob", "email": "bob@example.com", "password": PASSWORD},
        )
        self.assertEqual(missing.status_code, 422, missing.text)

    def test_invalid_fields_are_rejected(self) -> None:
        self.assertEqual(self.signup(username="ab").status_code, 422)
        self.assertEqual(self.signup(username="bad name").status_code, 422)
        self.assertEqual(self.signup(password="short").status_code, 422)
        self.assertEqual(self.signup(email="not-an-email").status_code, 422)

    def test_referral_code_links_referrer(self) -> None:
        referrer = self.signup()
        self.assertEqual(referrer.status_code, 201, referrer.text)
        code = referrer.json()["user"]["referral_code"]

        referred = self.signup(
            username="bob", email="bob@example.com", referral_code=code
        )
        self.assertEqual(referred.status_code, 201, referred.text)

        alice = self.fetch("SELECT id FROM users WHERE username = ?", ("alice",))
        bob = self.fetch("SELECT referred_by FROM users WHERE username = ?", ("bob",))
        self.assertEqual(bob["referred_by"], alice["id"])

    def test_unknown_referral_code_is_ignored(self) -> None:
        response = self.signup(referral_code="NOPE2345")
        self.assertEqual(response.status_code, 201, response.text)
        row = self.fetch("SELECT referred_by FROM users WHERE username = ?", ("alice",))
        self.assertIsNone(row["referred_by"])


class LoginTests(AuthApiTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.assertEqual(self.signup().status_code, 201)

    def test_login_by_username_and_by_email(self) -> None:
        by_username = self.client.post(
            "/auth/login", json={"identity": "alice", "password": PASSWORD}
        )
        self.assertEqual(by_username.status_code, 200, by_username.text)
        self.assertEqual(by_username.json()["user"]["username"], "alice")

        by_email = self.client.post(
            "/auth/login", json={"identity": "ALICE@EXAMPLE.COM", "password": PASSWORD}
        )
        self.assertEqual(by_email.status_code, 200, by_email.text)
        self.assertEqual(by_email.json()["user"]["email"], "alice@example.com")

        row = self.fetch("SELECT last_login_at FROM users WHERE username = ?", ("alice",))
        self.assertIsNotNone(row["last_login_at"])

    def test_wrong_password_and_unknown_identity_share_message(self) -> None:
        wrong = self.client.post(
            "/auth/login", json={"identity": "alice", "password": "wrong password"}
        )
        unknown = self.client.post(
            "/auth/login", json={"identity": "nobody", "password": "whatever1"}
        )
        self.assertEqual(wrong.status_code, 401, wrong.text)
        self.assertEqual(unknown.status_code, 401, unknown.text)
        self.assertEqual(wrong.json()["detail"], unknown.json()["detail"])

    def test_sixth_failed_attempt_is_throttled(self) -> None:
        for attempt in range(5):
            response = self.client.post(
                "/auth/login", json={"identity": "alice", "password": "not it"}
            )
            self.assertEqual(response.status_code, 401, f"attempt {attempt + 1}")

        blocked = self.client.post(
            "/auth/login", json={"identity": "alice", "password": "not it"}
        )
        self.assertEqual(blocked.status_code, 429, blocked.text)

        # Even the correct password is refused until the window passes.
        still_blocked = self.client.post(
            "/auth/login", json={"identity": "alice", "password": PASSWORD}
        )
        self.assertEqual(still_blocked.status_code, 429, still_blocked.text)

    def test_successful_login_resets_failures(self) -> None:
        for _ in range(4):
            self.assertEqual(
                self.client.post(
                    "/auth/login", json={"identity": "alice", "password": "nope"}
                ).status_code,
                401,
            )
        self.assertEqual(
            self.client.post(
                "/auth/login", json={"identity": "alice", "password": PASSWORD}
            ).status_code,
            200,
        )
        for _ in range(4):
            self.assertEqual(
                self.client.post(
                    "/auth/login", json={"identity": "alice", "password": "nope"}
                ).status_code,
                401,
            )


class SessionTests(AuthApiTestCase):
    def test_me_with_cookie_and_with_bearer(self) -> None:
        token = self.signup().json()["token"]

        with_cookie = self.client.get("/auth/me")
        self.assertEqual(with_cookie.status_code, 200, with_cookie.text)
        self.assertEqual(with_cookie.json()["username"], "alice")

        self.client.cookies.clear()
        with_bearer = self.client.get(
            "/auth/me", headers={"Authorization": f"Bearer {token}"}
        )
        self.assertEqual(with_bearer.status_code, 200, with_bearer.text)
        self.assertEqual(with_bearer.json()["username"], "alice")

    def test_me_without_credentials_is_401(self) -> None:
        self.assertEqual(self.client.get("/auth/me").status_code, 401)

    def test_logout_invalidates_the_token(self) -> None:
        token = self.signup().json()["token"]
        logout = self.client.post("/auth/logout")
        self.assertEqual(logout.status_code, 200, logout.text)
        self.assertIn("max-age=0", logout.headers.get("set-cookie", "").lower())

        self.client.cookies.clear()
        after = self.client.get(
            "/auth/me", headers={"Authorization": f"Bearer {token}"}
        )
        self.assertEqual(after.status_code, 401, after.text)

    def test_banned_user_is_403(self) -> None:
        token = self.signup().json()["token"]
        self.sql("UPDATE users SET status = 'banned' WHERE username = ?", ("alice",))
        self.client.cookies.clear()
        response = self.client.get(
            "/auth/me", headers={"Authorization": f"Bearer {token}"}
        )
        self.assertEqual(response.status_code, 403, response.text)

    def test_expired_session_is_401(self) -> None:
        token = self.signup().json()["token"]
        self.sql("UPDATE sessions SET expires_at = '2000-01-01T00:00:00.000+00:00'")
        self.client.cookies.clear()
        response = self.client.get(
            "/auth/me", headers={"Authorization": f"Bearer {token}"}
        )
        self.assertEqual(response.status_code, 401, response.text)

    def test_password_hash_never_in_any_response(self) -> None:
        signup = self.signup()
        token = signup.json()["token"]
        login = self.client.post(
            "/auth/login", json={"identity": "alice", "password": PASSWORD}
        )
        me = self.client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
        logout = self.client.post("/auth/logout")

        for response in (signup, login, me, logout):
            self.assertNotIn("scrypt$", response.text)
            self.assertNotIn("password_hash", response.text)


class CookieFlagTests(unittest.TestCase):
    def test_secure_flag_only_when_configured(self) -> None:
        for secure in (False, True):
            with self.subTest(secure=secure), tempfile.TemporaryDirectory() as tmp:
                settings = Settings(
                    database_path=Path(tmp) / "panel.db",
                    embed_worker=False,
                    allow_url_expansion=False,
                    cookie_secure=secure,
                    log_level="WARNING",
                )
                app = create_app(settings)
                with TestClient(app) as client:
                    response = client.post("/auth/signup", json=signup_payload())
                    self.assertEqual(response.status_code, 201, response.text)
                    cookie = response.headers.get("set-cookie", "").lower()
                    self.assertIn("httponly", cookie)
                    self.assertIn("samesite=lax", cookie)
                    if secure:
                        self.assertIn("; secure", cookie)
                    else:
                        self.assertNotIn("; secure", cookie)


class AdminGuardTests(unittest.TestCase):
    def test_admin_session_or_legacy_key_can_operate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "panel.db"
            settings = Settings(
                database_path=db_path,
                embed_worker=False,
                allow_url_expansion=False,
                admin_api_key="top-secret",
                log_level="WARNING",
            )
            app = create_app(settings)
            with TestClient(app) as client:
                first = client.post("/orders", json=_ORDER_BODY).json()
                # No credentials at all -> rejected.
                self.assertEqual(
                    client.post(f"/orders/{first['id']}/cancel").status_code, 401
                )
                # Legacy header still works.
                legacy = client.post(
                    f"/orders/{first['id']}/cancel",
                    headers={"X-Admin-Key": "top-secret"},
                )
                self.assertEqual(legacy.status_code, 200, legacy.text)
                # The same guard protects /complete (404 = guard passed, no order).
                self.assertEqual(
                    client.post("/orders/missing/complete").status_code, 401
                )
                self.assertEqual(
                    client.post(
                        "/orders/missing/complete",
                        headers={"X-Admin-Key": "top-secret"},
                    ).status_code,
                    404,
                )

                # A plain customer session is not enough.
                bob = client.post(
                    "/auth/signup",
                    json=signup_payload(username="bob", email="bob@example.com"),
                )
                self.assertEqual(bob.status_code, 201, bob.text)
                second = client.post("/orders", json=_ORDER_BODY).json()
                self.assertEqual(
                    client.post(f"/orders/{second['id']}/cancel").status_code, 401
                )

                # An admin session is accepted, with no header at all.
                root = client.post(
                    "/auth/signup",
                    json=signup_payload(username="root", email="root@example.com"),
                )
                self.assertEqual(root.status_code, 201, root.text)
                connection = sqlite3.connect(str(db_path))
                try:
                    connection.execute(
                        "UPDATE users SET role = 'admin' WHERE username = ?", ("root",)
                    )
                    connection.commit()
                finally:
                    connection.close()

                third = client.post("/orders", json=_ORDER_BODY).json()
                by_session = client.post(f"/orders/{third['id']}/cancel")
                self.assertEqual(by_session.status_code, 200, by_session.text)
                # ... and an invalid header does not veto the admin session.
                fourth = client.post("/orders", json=_ORDER_BODY).json()
                mixed = client.post(
                    f"/orders/{fourth['id']}/cancel",
                    headers={"X-Admin-Key": "wrong"},
                )
                self.assertEqual(mixed.status_code, 200, mixed.text)


class PasswordHashingTests(unittest.TestCase):
    def test_stored_format_and_round_trip(self) -> None:
        stored = hash_password(PASSWORD)
        parts = stored.split("$")
        self.assertEqual(parts[0], "scrypt")
        self.assertEqual(parts[1:4], ["16384", "8", "1"])
        self.assertEqual(len(base64.b64decode(parts[4])), 16)
        self.assertEqual(len(base64.b64decode(parts[5])), 32)

        self.assertTrue(verify_password(PASSWORD, stored))
        self.assertFalse(verify_password("wrong password", stored))

    def test_salt_is_random(self) -> None:
        self.assertNotEqual(hash_password(PASSWORD), hash_password(PASSWORD))

    def test_malformed_stored_hash_is_false(self) -> None:
        self.assertFalse(verify_password(PASSWORD, "garbage"))
        self.assertFalse(verify_password(PASSWORD, "scrypt$16384$8$1$!!$!!"))


class ThrottleTests(unittest.TestCase):
    def test_block_clears_after_the_window(self) -> None:
        now = [0.0]
        throttle = LoginThrottle(limit=2, window_seconds=60, clock=lambda: now[0])
        throttle.record_failure("alice")
        self.assertIsNone(throttle.retry_after("alice"))
        throttle.record_failure("alice")
        self.assertIsNotNone(throttle.retry_after("alice"))
        now[0] = 61.0
        self.assertIsNone(throttle.retry_after("alice"))


class CreateAdminScriptTests(unittest.TestCase):
    def test_creates_a_new_admin(self) -> None:
        asyncio.run(self._creates_a_new_admin())

    async def _creates_a_new_admin(self) -> None:
        from scripts.create_admin import ensure_admin

        db = Database(":memory:")
        await db.migrate()
        try:
            public_id, action = await ensure_admin(
                db, username="root", email="root@example.com", password=PASSWORD
            )
            self.assertEqual(action, "created")
            row = await db.fetchone(
                "SELECT * FROM users WHERE email = ?", ("root@example.com",)
            )
            self.assertEqual(row["role"], "admin")
            self.assertEqual(row["status"], "active")
            self.assertEqual(row["public_id"], public_id)
            self.assertEqual(len(row["referral_code"]), 8)
            self.assertTrue(verify_password(PASSWORD, row["password_hash"]))
        finally:
            await db.close()

    def test_promotes_an_existing_account_by_email(self) -> None:
        asyncio.run(self._promotes_an_existing_account())

    async def _promotes_an_existing_account(self) -> None:
        from app.auth.accounts import create_user
        from scripts.create_admin import ensure_admin

        db = Database(":memory:")
        await db.migrate()
        try:
            async with db.transaction() as conn:
                user_id = await create_user(
                    conn,
                    username="alice",
                    email="alice@example.com",
                    password_hash=hash_password(PASSWORD),
                )

            public_id, action = await ensure_admin(
                db,
                username="ignored",
                email="ALICE@EXAMPLE.COM",
                password="another-password",
            )
            self.assertEqual(action, "promoted")
            row = await db.fetchone("SELECT * FROM users WHERE id = ?", (user_id,))
            self.assertEqual(row["role"], "admin")
            self.assertEqual(row["public_id"], public_id)

            count = await db.fetchone("SELECT COUNT(*) AS n FROM users")
            self.assertEqual(count["n"], 1)
        finally:
            await db.close()


class CreateAdminPromptTests(unittest.TestCase):
    def test_mismatched_passwords_abort(self) -> None:
        from scripts import create_admin

        with patch.object(
            create_admin.getpass, "getpass", side_effect=["password-one", "password-two"]
        ):
            with self.assertRaises(SystemExit):
                create_admin._read_password()

    def test_short_password_aborts(self) -> None:
        from scripts import create_admin

        with patch.object(create_admin.getpass, "getpass", side_effect=["short", "short"]):
            with self.assertRaises(SystemExit):
                create_admin._read_password()


class SessionStoreTests(unittest.TestCase):
    def test_create_lookup_delete_and_ttl(self) -> None:
        asyncio.run(self._scenario())

    async def _scenario(self) -> None:
        from app.auth.accounts import create_user
        from app.auth.sessions import (
            create_session,
            delete_session,
            delete_user_sessions,
            lookup_session,
        )
        from app.util import parse_iso, utc_now

        db = Database(":memory:")
        await db.migrate()
        try:
            async with db.transaction() as conn:
                user_id = await create_user(
                    conn,
                    username="sess",
                    email="sess@example.com",
                    password_hash=hash_password(PASSWORD),
                )
            settings = Settings(session_ttl_hours=1)
            first = await create_session(db, user_id, settings=settings)
            second = await create_session(db, user_id, settings=settings)

            stored = await db.fetchone(
                "SELECT token_hash, expires_at FROM sessions WHERE user_id = ?",
                (user_id,),
            )
            self.assertEqual(len(stored["token_hash"]), 64)
            self.assertNotEqual(stored["token_hash"], first)
            minutes = (parse_iso(stored["expires_at"]) - utc_now()).total_seconds() / 60
            self.assertGreater(minutes, 58)
            self.assertLessEqual(minutes, 60)

            self.assertEqual(await lookup_session(db, first), user_id)
            await delete_session(db, first)
            self.assertIsNone(await lookup_session(db, first))
            self.assertEqual(await lookup_session(db, second), user_id)

            self.assertEqual(await delete_user_sessions(db, user_id), 1)
            self.assertIsNone(await lookup_session(db, second))
        finally:
            await db.close()


if __name__ == "__main__":
    unittest.main()
