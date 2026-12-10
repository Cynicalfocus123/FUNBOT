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

# TASK 17 — Customer Support, Affiliate, API and Notifications pages

Requires: tasks 08–16 and 18. Edit only `dashboard.html`, `app.js` and `api.js` (only to add `api.put` / `api.upload` if task 16 did not). Keep the current look. These replace the current "Coming soon" views. I approve removing `comingSoonView` if nothing uses it any more. All user-supplied text is escaped before it is inserted into HTML.

1. **Support** (`#support`): ticket list with status pills; the sidebar "1 MESSAGE" badge shows the real number of tickets in `pending_customer` (hidden when 0); a "New ticket" form (subject, category, optional order picker from the user's own orders, message, up to 3 attachments with the same limits as the backend); a ticket thread view with a reply box and a Close button.
2. **Affiliate** (`#affiliate`, also opened by the "Refer and Earn" button): referral link with a Copy button, number of referred users, held / available / paid totals, commissions table, "Withdraw to wallet" button (disabled below the minimum; shows the minimum).
3. **API** (`#api`): uses the `/api-section/*` endpoints from task 18. Create a key (name) → show the full key ONCE in a copy box with a warning; list keys (prefix, name, status, created, last used, orders, spend, Revoke); a "Test connection" box (paste key → `POST /api-section/test` → show ok + balance or the error); documentation rendered from `GET /api-section/docs` with the panel's own URL.
4. **Notifications** (`#settings`): the three email preference toggles; webhooks list, add (URL + event checkboxes → show the secret once), disable, Send test.
5. **Invoice** (`#invoice`): deposit transactions grouped by month, with a "Download CSV" button (built in the browser from `/me/wallet`, with the same formula-injection escaping as task 09). `/me/wallet` returns only the latest 50 transactions, so say "Last 50 transactions" on the page.
6. **Updates** (`#updates`): keep it as a simple static changelog list (no backend).
