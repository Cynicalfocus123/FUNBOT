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

# TASK 03 — Wallet: charge orders, refunds, deposit requests, "my orders"

Requires: tasks 01–02.

1. **Wallet module** `app/wallet.py` with `async def apply(conn, user_id, amount_cents, kind, *, order_id=None, note=None, created_by=None) -> int` that runs INSIDE the caller's transaction: `UPDATE users SET balance_cents = balance_cents + ? WHERE id = ? AND balance_cents + ? >= 0`; if no row changed, raise `InsufficientFunds`; then insert a `wallet_transactions` row with `balance_after_cents`. Returns the new balance. This is the ONLY place that changes `balance_cents`.
2. **Charge formula:** `charge_cents = ceil(price_per_1000_cents * quantity / 1000)` using integer math only (no floats). Put it in one helper and use it everywhere.
3. **POST /orders now requires a logged-in user.** The wallet debit (`kind='order_charge'`) and the order INSERT (with `user_id` and `charge_cents`) must happen in ONE database transaction. If the insert fails, the debit is rolled back. Insufficient balance → HTTP 402 with a message that includes the balance. Add a method to `QueueManager` that accepts an open connection (or a charged variant of `enqueue`) — do not break the existing `enqueue` signature used by tests.
4. **Idempotency:** a replayed `Idempotency-Key` from the same user returns the original order and charges NOTHING again.
5. **Refunds (automatic):** when an order becomes `cancelled`, `failed` or `dead_letter`, refund `charge_cents - refunded_cents` with `kind='refund'` in the SAME transaction as the status change, and update `refunded_cents`. Hook this inside `QueueManager` where those status transitions happen.
6. **Partial delivery:** add `QueueManager.mark_partial(order_id, delivered_quantity)` → status `partial`, sets `delivered_quantity`, refunds `charge_cents - ceil(charge_cents * delivered_quantity / quantity)` minus anything already refunded. A refund can never make `refunded_cents` exceed `charge_cents`.
7. **Customer endpoints** (logged-in user, only their own data; another user's order → 404):
   - `GET /me/orders?status=&search=&limit=&offset=` — `status` accepts the UI tabs: `all`, `pending`, `in_progress`, `processing` (= awaiting), `completed`, `partial`, `cancelled`, `refunds` (= orders with refunded_cents > 0). `search` matches public_id, service name or link. Returns the orders plus a `counts` object with one count per tab.
   - `GET /me/orders/{public_id}`
   - `POST /me/orders/{public_id}/cancel` — only when status is `pending`; refunds in full.
   - `GET /me/wallet` — balance + last 50 wallet transactions.
   - `POST /me/deposits` — body `amount_cents` (minimum from new setting `SMM_MIN_DEPOSIT_CENTS`, default 100), `method` (text), `reference` (optional). Creates a `deposit_requests` row with status `pending`. It does NOT add money — an admin approves it in task 07.
   - `GET /me/deposits` — the user's deposit requests.
8. **Admin-only reads:** `GET /orders` and `GET /orders/{public_id}` (all users' orders) now require `X-Admin-Key` or an admin session.
9. **Tests** in `tests/test_wallet.py`: an order charges the right cents; balance too low → 402 and no order row; two concurrent orders whose total exceeds the balance → exactly one succeeds and the balance never goes negative; idempotent replay does not charge twice; user cancel → full refund; failed and dead_letter → automatic refund; partial refund math (e.g. 1000 ordered, 400 delivered); refunded_cents never exceeds charge_cents; user A cannot see or cancel user B's order; a deposit request creates a pending row and does not change the balance; every balance change has a matching wallet_transactions row whose `balance_after_cents` equals the user's balance.
