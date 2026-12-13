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

---

# TASK 21 — Admin support search: every customer record, same IDs, fast lookup

Requires: tasks 01–20. Backend: `app/admin/routes.py` (+ `app/db.py` for one migration, + `app/models.py` if needed). Pages: `admin.html`, `admin.js`, plus `app.js` ONLY for requirement 7. Read-only for customers: no money moves in this task.

**Goal:** a customer sends a support message with any ID they see (order `#…`, payment `F-…`, wallet `T-…`, ticket id) or just their username/email, and the admin finds it in seconds and sees exactly what the customer sees, with the same IDs.

**What already exists — build on it, do not duplicate:** `GET /admin/orders` (filters status / user / service / search / from / to), `GET /admin/deposits` (status filter only), `GET /admin/users/{public_id}` (last 20 orders + last 20 wallet rows), and the admin Users, Orders and Deposits pages.

1. **Same IDs everywhere.** Customer orders show `#` + the first 10 characters of the order id; payments show `F-…`. The admin shows the SAME short IDs (full id on hover) with a copy button. Searching for `#abc123def4`, `abc123def4`, the full order id, `F-10001` or `10001` must find the record.
2. **Orders search (`GET /admin/orders`):** `user` matches username, email or user public id, case-insensitive and partial (`LIKE`). `search` also matches the order id with or without `#` (prefix match), the service name and the provider reference. Add `total` (all matches, not just this page) to the response so the page can paginate: return `{ "orders": [...], "total": n }` and update `admin.js` to match. Keep pagination with `limit` / `offset`.
3. **Payments search (`GET /admin/deposits`):** add `q` (matches payment ID `F-…` with or without `F-`, username, email, method name, transfer reference), `method_code`, `user`, `from`, `to`, `min_cents`, `max_cents`, `limit`, `offset`. Return `{ "deposits": [...], "total": n, "counts": {pending, approved, rejected} }`. Each row: payment ID, date, user (username + email), method, paid, bonus, added to balance, status, transfer reference, admin note, decided by, decided at. Update `admin.js` for the new shape.
4. **Wallet transaction IDs:** show every wallet transaction as `T-` + its id, to the customer (Wallet page and Invoice page, new first column) and to the admin. New endpoint `GET /admin/wallet-transactions` with `q` (T-id, username, email, note), `user`, `kind`, `from`, `to`, `limit`, `offset` → `{ "transactions": [...], "total": n }`, each row with user, kind, amount, balance after, linked order short id, note, created by.
5. **One search box for everything:** a search field in the admin top bar (shortcut `/` focuses it). `GET /admin/search?q=` (min 2 characters) returns up to 8 matches per group: users (username, email, public id, balance), orders, payments, wallet transactions, tickets. Results open in a dropdown grouped by type; Enter or click opens that record (order → order detail, payment → payment row/drawer, user → user drawer, ticket → ticket). An exact ID match is listed first.
6. **User drawer = the customer's view.** Replace the "last 20" lists with tabs Orders / Payments / Wallet / Tickets, each paginated (25 per page) with the SAME columns, labels, status names and IDs as the customer's own pages (Orders page, Fund History, Wallet). Add "Copy username" and "Copy email" buttons. The admin can open any order or payment from here.
7. **Customer side, `app.js` only:** add the `T-` column to the Wallet and Invoice tables (requirement 4). Change nothing else on customer pages.
8. **Search safety:** every search value is a bound SQL parameter. In `LIKE` patterns, escape `%`, `_` and `\` (use `ESCAPE '\'`) so a customer name containing `%` cannot match everything. Trim input, max 100 characters. All user-supplied text is escaped before it is inserted into HTML. All new endpoints are admin-only (customers → 403).
9. **Speed:** one migration (next version) adding the indexes these searches need (for example `deposit_requests(user_id, id)`, `deposit_requests(created_at)`, `wallet_transactions(created_at)`, `orders(created_at)` if missing). Add a test that creates 5,000 orders and 5,000 deposits and checks the search answers correctly.
10. **Tests** in `tests/test_admin_search.py`: find an order by `#shortid`, by short id without `#`, by full id, by username, by email (any letter case); find a payment by `F-10001` and by `10001`, by reference and by email; find a wallet row by `T-id`; `/admin/search` groups and exact-match-first; `%` and `_` in a search do not match everything; totals and pagination are correct; customers get 403 on every new endpoint.
11. **Check it in a real browser** if you can: create a customer with 2 orders and 1 payment, then as admin find each one by its ID and by the username/email using the top-bar search and the page filters, and open the user drawer tabs. If you cannot open a browser, say so. Do not claim it was checked.
