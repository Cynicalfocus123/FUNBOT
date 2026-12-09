## HARD RULES (follow on every response)
1. Do NOT delete, remove, rename or overwrite any existing file, function, class, table, column or test without telling me first and getting my OK. Database changes are ADD-only migrations.
2. Work ONLY inside the project folder "smm panel" (E:\mstar companies\smm panel). Do not touch any other folder.
3. Be precise. Do ONLY this task. Do not refactor, rename or restyle anything this task does not list.
4. Do NOT skip anything. Every numbered requirement below is mandatory. If one is impossible, stop and tell me why instead of skipping it.
5. Scope boundary (see README.md): no bot accounts, fake account creation, credential/session harvesting, CAPTCHA/SMS bypass, or proxy rotation to avoid detection. Fulfilment only goes through a provider adapter.
6. LIVE FOLDER: `live/` is the copy that goes to the server and must ALWAYS match the project. Never edit files inside `live/` directly - change the project file, then run `python -m scripts.sync_live`. Run it after your last change, then run the test command (`tests/test_live_sync.py` fails if `live/` is out of date). The task is NOT done until `live/` is synced and all tests pass. Files inside `live/` are allowed to change only through this script.
7. GIT: Do NOT run git commit, git push or any other git command that changes history. Claude reviews your work, then commits and pushes it to GitHub.

## Project context
- Backend: Python 3.10+, FastAPI, aiosqlite (SQLite WAL), pydantic v2, pydantic-settings. Code is in `app/`, tests in `tests/` (unittest).
- Test command: `python -m unittest discover -s tests -t .`
- Follow existing patterns: `Database.transaction()` for every write (BEGIN IMMEDIATE), settings in `app/config.py` (SMM_ env vars, also add them to `.env.example`), routes added to `create_app()` in `app/api.py` (use APIRouter modules), dataclasses/enums in `app/models.py`.
- Money is ALWAYS integer cents (`*_cents` columns). Never store money as float.
- Front-end files (index.html, service.html, auth.html, dashboard.html, app.js, data.js) are NOT part of this task unless the task says so.

## When you finish, reply with exactly these 5 things
1. A table with EVERY numbered requirement of this task → DONE / NOT DONE (+ reason if not done).
2. The list of files you created or changed.
3. The full output of the test command. All old and new tests must pass.
4. Anything you removed or changed in existing code, and why.
5. The output of `python -m scripts.sync_live --check` (it must say "live/ is in sync").

---

# TASK 02 — Sign up, log in, log out, roles

Requires: task 01. Create the package `app/auth/` and wire it into `create_app()`.

1. **Password hashing** in `app/auth/passwords.py` using only the standard library: `hashlib.scrypt` with a random 16-byte salt (`secrets.token_bytes`), n=2**14, r=8, p=1, dklen=32. Stored format: `scrypt$16384$8$1$<salt_b64>$<hash_b64>`. `verify_password()` uses `hmac.compare_digest`. No new pip packages.
2. **Sessions** in `app/auth/sessions.py`: create the token with `secrets.token_urlsafe(32)`, store only its SHA-256 hash in `sessions`, expiry from new setting `SMM_SESSION_TTL_HOURS` (default 168). Functions: create, look up (ignores expired), delete one, delete all for a user.
3. **Dependencies** in `app/auth/deps.py`: `get_current_user` (reads `Authorization: Bearer <token>` first, then cookie `smm_session`; 401 if missing/invalid/expired; 403 if the user is banned), `get_optional_user`, `require_role(*roles)`, `require_admin`.
4. **POST /auth/signup** — body: `username` (3–20 chars, letters/numbers/underscore), `email`, `password` (min 8 chars), `accept_terms` (must be true), optional `referral_code`. Username and email unique (case-insensitive) → 409 with a clear message. Creates the user with role `customer`, a unique `public_id` and a unique 8-character `referral_code`. If `referral_code` matches an existing user, set `referred_by`. Returns 201 with the user (no password hash) and the token, and sets the session cookie.
5. **POST /auth/login** — body: `identity` (username OR email), `password`. Unknown user and wrong password return the SAME 401 message. Updates `last_login_at`. Returns user + token and sets the cookie.
6. **Cookie settings:** name `smm_session`, HttpOnly, SameSite=Lax, Path=/, Max-Age = session TTL, `Secure` only when new setting `SMM_COOKIE_SECURE=true`.
7. **POST /auth/logout** deletes the current session and clears the cookie. **GET /auth/me** returns the current user.
8. **Login throttling:** after 5 failed logins for the same identity within 15 minutes, return 429 for that identity until the window passes. In-memory is fine (add a code comment that it is per-process).
9. **First admin:** add `scripts/create_admin.py`, run as `python -m scripts.create_admin --username NAME --email EMAIL`. It asks for the password with `getpass` (twice, must match), creates the user with role `admin`, or promotes an existing user with that email to admin. It never prints the password.
10. **Existing admin endpoints** (`/orders/{id}/cancel`, `/orders/{id}/complete`) must now accept EITHER the existing `X-Admin-Key` header OR a logged-in admin session. Keep the old header working.
11. **Tests** in `tests/test_auth.py`: signup ok; duplicate username/email (any letter case) → 409; terms not accepted → 422; login by username and by email; wrong password → 401 with the same message as unknown user; 6th failed attempt → 429; /auth/me with Bearer and with cookie; logout invalidates the token; banned user → 403; expired session → 401; the password hash never appears in any response.
