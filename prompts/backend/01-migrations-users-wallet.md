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

# TASK 01 — Versioned migrations + users, sessions, wallet tables

Requires: nothing (first task). Only change `app/db.py`, `app/models.py`, and add `tests/test_migrations.py`.

1. **Migration list.** In `app/db.py` replace the single `SCHEMA_VERSION` approach with an ordered list `_MIGRATIONS: list[tuple[int, str]]`. Version 1 = the existing `_DDL` text, unchanged. `migrate()` reads the current version, applies every migration with a higher version in order, each inside its own transaction, and inserts a `schema_version` row for each. Calling `migrate()` again must do nothing. Keep `_seed()` as it is.
2. **Version 2 — `users` table:** `id` INTEGER PK AUTOINCREMENT, `public_id` TEXT UNIQUE NOT NULL, `username` TEXT NOT NULL UNIQUE COLLATE NOCASE, `email` TEXT NOT NULL UNIQUE COLLATE NOCASE, `password_hash` TEXT NOT NULL, `role` TEXT NOT NULL DEFAULT 'customer' CHECK (role IN ('customer','reseller','admin')), `status` TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','banned')), `balance_cents` INTEGER NOT NULL DEFAULT 0 CHECK (balance_cents >= 0), `referral_code` TEXT UNIQUE, `referred_by` INTEGER REFERENCES users(id), `created_at`, `updated_at`, `last_login_at` TEXT.
3. **Version 2 — `sessions` table:** `token_hash` TEXT PK (SHA-256 hex of the token — never store the raw token), `user_id` INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, `created_at`, `expires_at`, `ip`, `user_agent`. Index on `user_id`.
4. **Version 2 — `wallet_transactions` table:** `id` PK, `user_id` NOT NULL REFERENCES users(id), `kind` TEXT NOT NULL CHECK (kind IN ('deposit','order_charge','refund','admin_credit','admin_debit','referral_commission')), `amount_cents` INTEGER NOT NULL (positive = money in, negative = money out), `balance_after_cents` INTEGER NOT NULL, `order_id` INTEGER NULL REFERENCES orders(id), `note` TEXT, `created_by` INTEGER NULL REFERENCES users(id), `created_at` TEXT NOT NULL. Index on (`user_id`, `id`).
5. **Version 2 — `deposit_requests` table:** `id` PK, `user_id` NOT NULL REFERENCES users(id), `amount_cents` INTEGER NOT NULL CHECK (amount_cents > 0), `method` TEXT NOT NULL, `reference` TEXT, `status` TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')), `created_at`, `decided_at`, `decided_by` INTEGER NULL REFERENCES users(id), `note` TEXT.
6. **Version 2 — extend `orders`** using `ALTER TABLE ... ADD COLUMN` only: `user_id` INTEGER NULL REFERENCES users(id), `charge_cents` INTEGER NOT NULL DEFAULT 0, `refunded_cents` INTEGER NOT NULL DEFAULT 0, `delivered_quantity` INTEGER NULL. Add index `ix_orders_user` on (`user_id`, `created_at`).
7. **Order statuses.** In `app/models.py` add `PARTIAL = "partial"` and `REFUNDED = "refunded"` to `OrderStatus`. Do not change existing values.
8. **Models.** In `app/models.py` add enums `Role` (customer, reseller, admin), `UserStatus` (active, banned), `WalletKind` (the 6 kinds above), and dataclasses `User` (all columns except `password_hash`, with `from_row`) and `WalletTransaction` (with `from_row`).
9. **Tests** in `tests/test_migrations.py`: (a) a fresh database migrates to the latest version and all new tables/columns exist; (b) a database created with ONLY the version-1 DDL and one existing order upgrades to version 2 and the order row is still there with `charge_cents = 0`; (c) running `migrate()` twice raises no error and adds no duplicate `schema_version` rows; (d) inserting a user with negative `balance_cents` fails.
