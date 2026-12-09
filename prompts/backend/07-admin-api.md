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

# TASK 07 — Admin API (users, balances, services, orders, deposits)

Requires: tasks 01–06. All routes go in `app/admin/routes.py`, prefix `/admin`, and all require an admin session (or `X-Admin-Key`). Every change writes an `audit_log` row (task 04).

1. **Users:** `GET /admin/users?search=&role=&status=&limit=&offset=` (username, email, role, status, balance, total spent, order count, created_at, last_login_at); `GET /admin/users/{public_id}` (plus the last 20 orders and last 20 wallet transactions).
2. **Ban / unban:** `POST /admin/users/{public_id}/ban` (body `reason`) sets status `banned` and deletes all their sessions; `POST /admin/users/{public_id}/unban`. An admin cannot ban themself.
3. **Roles:** `POST /admin/users/{public_id}/role` (body `role`). An admin cannot remove their own admin role. There must always be at least one active admin (reject the change otherwise).
4. **Balance adjustments:** `POST /admin/users/{public_id}/balance` with body `amount_cents` (non-zero; positive = credit, negative = debit) and `note` (required, min 3 chars). Uses `app/wallet.py` with kind `admin_credit` / `admin_debit` and `created_by` = the admin. A debit cannot make the balance negative (400).
5. **Deposits:** `GET /admin/deposits?status=`; `POST /admin/deposits/{id}/approve` (adds the money via wallet kind `deposit`, sets status approved, decided_by, decided_at — all in ONE transaction; approving twice must not add money twice); `POST /admin/deposits/{id}/reject` (body `note`).
6. **Services:** `GET /admin/services` (includes cost, price, margin %, provider, enabled); `POST /admin/services` (create); `PATCH /admin/services/{code}` (any editable field from task 05); `POST /admin/services/bulk` with body `{codes: [...], action: "enable" | "disable" | "set_markup", markup_bps?}`. No delete endpoint — disable instead. Categories: `GET /admin/categories`, `POST /admin/categories`, `PATCH /admin/categories/{id}`.
7. **Price rules:** `GET /admin/price-rules`, `POST /admin/price-rules`, `PATCH /admin/price-rules/{id}` (edit or enable/disable).
8. **Orders:** `GET /admin/orders?status=&user=&service=&search=&from=&to=&limit=&offset=`; `POST /admin/orders/{public_id}/cancel` (refund), `/complete`, `/partial` (body `delivered_quantity`), `/resend` (requeue a failed or dead_letter order — only if it was NOT refunded yet; otherwise 409).
9. **Refill requests:** `GET /admin/refills?status=`, `POST /admin/refills/{id}/done`, `POST /admin/refills/{id}/reject` (body `note`).
10. **Tests** in `tests/test_admin.py`: a customer gets 403 on every /admin route (loop over all of them); ban deletes sessions; cannot ban self; the last admin cannot be demoted; credit/debit create audit rows; a debit below zero is rejected; deposit approve is idempotent; bulk disable works; admin partial refunds correctly; resend is refused for a refunded order.
