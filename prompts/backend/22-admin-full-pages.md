## HARD RULES (follow on every response)
1. Do NOT delete, remove, rename or overwrite any existing file, function, class, table, column or test without telling me first and getting my OK. Database changes are ADD-only migrations.
2. Work ONLY inside the project folder "smm panel" (E:\mstar companies\smm panel). Do not touch any other folder.
3. Be precise. Do ONLY this task. Do not refactor, rename or restyle anything this task does not list.
4. Do NOT skip anything. Every numbered requirement below is mandatory. If one is impossible, stop and tell me why instead of skipping it.
5. Scope boundary (see README.md): no bot accounts, fake account creation, credential/session harvesting, CAPTCHA/SMS bypass, or proxy rotation to avoid detection. Fulfilment only goes through a provider adapter.
6. LIVE FOLDER: `live/` is the copy that goes to the server and must ALWAYS match the project. Never edit files inside `live/` directly - change the project file, then run `python -m scripts.sync_live`. Run it after your last change, then run the test command (`tests/test_live_sync.py` fails if `live/` is out of date). The task is NOT done until `live/` is synced and all tests pass. Files inside `live/` are allowed to change only through this script.
7. GIT: Do NOT run git commit, git push or any other git command that changes history. Claude reviews your work, then commits and pushes it to GitHub.
8. NO SIDE PANELS: never build slide-in drawers or side panels. Every detail or edit screen is a FULL PAGE with its own URL (hash route) and a Back link. Small confirm dialogs for delete / money actions are still OK.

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

# TASK 22 — Replace every side panel in the admin with a full page

Requires: task 21 finished. Edit only `admin.html`, `admin.js` and `tests/test_static_site.py` (backend only if a page needs data no endpoint returns yet — say so in your report). Keep the current white look, colors and table styles.

**Why:** the owner does not want side panels. Every detail or edit view must open as a normal full page inside the admin layout (sidebar + top bar stay), with its own URL.

**I approve these removals** (hard rule 1 OK): the drawer element(s) in `admin.html` and `openDrawer`, `closeDrawer` and every `open…Drawer` / `save…Drawer` function in `admin.js`, once the full pages below replace them. Search first, and list everything you removed.

1. **User page** `#users/<public_id>` (replaces the user side panel): header with avatar, username, email, public id, role and status badges, "Copy username" / "Copy email"; the 4 stat cards (balance, spent, orders, joined); an Actions card (Ban/Unban, Change role, Adjust balance — each with the existing confirm dialog); and tabs **Orders / Payments / Wallet / Tickets** as sub-routes `#users/<id>/orders`, `/payments`, `/wallet`, `/tickets`, each a full-width paginated table (25 per page) with the same columns and IDs task 21 uses.
2. **Order page** `#orders/<order public id>`: order short id + full id with copy, customer (links to their user page), service, link, quantity, delivered, charge, refunded, status, provider reference, dates, the order's event timeline, and the existing action buttons (Cancel / Complete / Partial / Resend) with their confirm dialogs.
3. **Payment page** `#deposits/<F-id>`: payment id, customer (link), method, amount, bonus, added to balance, transfer reference, status, admin note, decided by / at, and Approve / Reject (with the existing dialogs) while it is pending.
4. **Service edit page** `#services/<code>/edit` and **new service** `#services/new`: every field from the current service form, laid out in sections (Basics, Pricing, Delivery, Provider), Save and Cancel at the bottom.
5. **Payment method edit page** `#deposits/methods/<code>/edit` and **new method** `#deposits/methods/new`: every field, instructions as a large textarea, the enable toggle, and the note that gateway methods stay off until a gateway is connected.
6. **Ticket page** `#tickets/<public_id>`: the existing ticket view, but reachable by URL.
7. **Every link opens these pages:** table rows, "View" buttons, the task 21 top-bar search results, and links between records (order → customer, payment → customer, user → order).
8. **Navigation that works like a website:** each page has a Back link ("← Users", "← Orders", …) that returns to the list with the same filters, search text and page number. The browser Back/Forward buttons work. Reloading the page reopens the same record. An unknown id shows a "Not found" page with a link back to the list. The sidebar keeps the parent section highlighted (Users for a user page, and so on).
9. **Edit pages:** Save shows a toast and returns to where the admin came from; Cancel or Back with unsaved changes asks "Discard changes?"; server errors show inline next to the form; the Save button is disabled while saving.
10. **Phone width (390px):** pages stack in one column, tables scroll sideways inside their card, nothing overflows the screen.
11. **All user-supplied text is escaped** before it is inserted into HTML (same as now).
12. **Tests** in `tests/test_static_site.py` (add, do not change existing ones): `admin.js` no longer contains `openDrawer` and `admin.html` has no drawer element.
13. **Check it in a real browser** if you can: open a user from the list, switch its tabs, open an order and a payment from it, use the browser Back button, reload on a user page, edit a service and a payment method and save, and check a 390px-wide screen. If you cannot open a browser, say so. Do not claim it was checked.
