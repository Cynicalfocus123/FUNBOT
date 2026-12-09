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

# TASK 12 — Referral / affiliate commissions

Requires: tasks 01–11.

1. **Settings:** `SMM_REFERRAL_COMMISSION_BPS` (default 500 = 5%), `SMM_REFERRAL_MIN_PAYOUT_CENTS` (default 1000), `SMM_REFERRAL_HOLD_DAYS` (default 7).
2. **Migration v10 — `referral_commissions`:** `id` PK, `referrer_id` NOT NULL REFERENCES users(id), `referred_user_id` NOT NULL REFERENCES users(id), `order_id` NOT NULL UNIQUE REFERENCES orders(id) (one commission per order), `amount_cents` INTEGER NOT NULL, `status` TEXT NOT NULL CHECK (status IN ('held','available','paid','reversed')), `available_at` TEXT NOT NULL, `created_at`, `paid_at`.
3. **Earning:** when an order of a referred user becomes `completed` or `partial`, create a `held` commission = floor((charge_cents - refunded_cents) * bps / 10000), inside the same transaction as the status change. Do not create zero-amount commissions. A user never earns from their own orders.
4. **Reversal:** if that order is refunded later, set the commission to `reversed` if it is not paid yet. If it was already paid, record a negative adjustment that is subtracted from the referrer's next payout (never make a wallet balance negative — carry the amount forward).
5. **Release:** `release_due_commissions()` moves `held` → `available` after `SMM_REFERRAL_HOLD_DAYS` (scheduled in task 13).
6. **Payout to wallet:** `POST /me/referrals/withdraw` moves ALL `available` commissions (minus any carried negative adjustment) into the user's wallet with kind `referral_commission`, in one transaction, only if the total ≥ `SMM_REFERRAL_MIN_PAYOUT_CENTS`; marks them `paid`.
7. **Endpoints:** `GET /me/referrals` → referral code, share link (`/auth.html?mode=signup&ref=CODE`), number of referred users, held / available / paid totals, last 50 commissions (show the referred username only, never the email). Admin: `GET /admin/referrals?referrer=&status=`.
8. **Abuse protection:** `referred_by` can only be set at signup and never changed later; if the new account signs up from the same IP as the referrer's last login within 24 h, ignore the referral and write an audit row.
9. **Tests** in `tests/test_referrals.py`: commission on a completed order; partial amount math; none for self-referral or unreferred users; reversal when refunded; held → available after N days (use an injectable clock); withdraw below the minimum is rejected; withdraw moves money and marks commissions paid exactly once.
