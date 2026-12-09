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
- Tests that check the list of applied migrations already use `_ALL_VERSIONS`; adding a new migration does not require editing them.

## When you finish, reply with exactly these 5 things
1. A table with EVERY numbered requirement of this task → DONE / NOT DONE (+ reason if not done).
2. The list of files you created or changed.
3. The full output of the test command. All old and new tests must pass.
4. Anything you removed or changed in existing code, and why.
5. The output of `python -m scripts.sync_live --check` (it must say "live/ is in sync").

## THIS PROMPT HAS 2 TASKS: 14 15
- Do them IN ORDER. Finish one task completely (code + tests passing) before starting the next.
- Your DONE / NOT DONE table must list EVERY numbered requirement of EVERY task (e.g. "T11-1", "T11-2", ... "T12-1").
- Do not stop after the first task. Do not summarise or merge requirements.

---

# TASK 14 — Connect the website: serve it from FastAPI + real login, sign-up, wallet

Requires: backend tasks 01–13. This task MAY edit `app/api.py` (static file serving only), `auth.html`, `dashboard.html`, `index.html`, `service.html`, `app.js`, and add `api.js`. Keep the current look exactly.

1. **Serve the site from FastAPI** so the browser and the API share one origin (cookies work): serve the front-end files AFTER all API routes are registered. Serve ONLY these files: `index.html`, `service.html`, `auth.html`, `dashboard.html`, `app.js`, `data.js`, `api.js`. Nothing else in the folder (no `app/`, `data/`, `.env`, `mockups/`, `prompts/`, `tests/`) may be downloadable — add a test that `/.env`, `/data/panel.db` and `/app/config.py` return 404.
2. **`api.js`** — a small wrapper: `api.get / post / patch(path, body)` using `fetch` with `credentials: "same-origin"`, JSON bodies, and errors thrown as `{status, message}`. On a 401 from a protected call, redirect to `auth.html?mode=login`.
3. **Sign up / log in** in `auth.html` call `POST /auth/signup` and `POST /auth/login`. Show the backend error messages inline (409 username taken, 429 too many attempts, etc.). Read `?ref=` from the URL and send it as `referral_code`. The pending-order flow (Buy Now → sign up → order placed) must still work, now through the API.
4. **Session:** replace all localStorage user/session logic with `GET /auth/me`. Logout calls `POST /auth/logout`. Remove the "$5.00 demo balance" text and logic — new users start at $0.00.
5. **Wallet:** the top-bar balance, the "Account Balance" card and the Deposit button use `GET /me/wallet`. The Deposit button opens a modal (amount, method select, reference) → `POST /me/deposits` → message "Deposit request sent — it will appear after approval". Add a Wallet view (`#wallet`) that lists wallet transactions and deposit requests.
6. **No money or user data in localStorage.** Remove the plain-text password storage from `app.js` and tell me exactly what you removed.
7. **When done,** list every function in `app.js` that still uses `localStorage`, and why.

---

# TASK 15 — Connect services, New Order and Orders to the backend

Requires: task 14. Edit only `app.js`, `service.html`, `index.html`, `dashboard.html`, `data.js`. Keep the current look.

1. **Catalog from the API:** Browse Services, the New Order dropdowns, the Search tab and the landing-page service links load from `GET /services` (with platform/category/search filters). `data.js` keeps only platform icons/colors and landing text — remove the fake generated catalog and tell me what you removed.
2. **Buy page** (`service.html`): packages and tiers come from the matching services; the price shown comes from `GET /services/{code}/quote?quantity=`.
3. **New Order:** the Charge box uses the quote endpoint (debounced 300 ms); submit calls `POST /orders` with an `Idempotency-Key` (a random UUID per submit, reused if the user double-clicks); a 402 (not enough balance) shows an "Add funds" button; drip-feed fields appear only when the service allows it.
4. **Bulk Order:** validate every line with the quote endpoint first; if the total is above the balance, place nothing; otherwise send each line through `POST /orders`.
5. **Orders page:** `GET /me/orders` with the status tabs and counts from the API, server-side search, and pagination (25 per page). Cancel → `POST /me/orders/{id}/cancel`; Refill → `POST /me/orders/{id}/refill`; show the backend's error text if refused.
6. **Remove the fake simulation** (`startSimulation`) and the seeded demo orders — real statuses come from the backend now. Auto-refresh the Orders page every 30 s while it is open.
7. **Summary cards** (Balance, My Orders, Total Spent) use real data.
8. **Landing page:** remove the made-up stats (orders, followers, likes, 300,000+ users, "4.9 from 12,480 reviews") and the 3 invented named reviews. Replace them with neutral text (e.g. "Fast delivery · Transparent pricing · Refill guarantee"). Do not invent new numbers or reviews.

