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

# TASK 19 — Buy page: select service, then link, then quantity

Requires: tasks 14–15. Edit only `service.html`, `app.js` (the buy page code) and `tests/test_static_site.py`. Do NOT change the dashboard New Order page, the backend, or the look of any other page.

**Why:** the buy page makes customers pick a fixed package (100, 500, 1,000 ...). It must work like the dashboard New Order form instead: choose a service, paste a link, type any quantity, see the charge, buy.

**APPROVED DESIGN (copy it exactly):** `mockups/buy-page-new/buy-page-new.html`. Open and read this file first. Use its layout, spacing, colors, labels and field order for the order card, plus its short hero line. `1-filled.png`, `2-choose-service.png`, `3-empty.png` and `4-phone.png` in the same folder show how it must look. Differences from the mockup:
- Its services and prices are SAMPLES. Do not copy the `S` / `P` sample data or its price math: services come from `GET /services` and the charge comes from the quote endpoint.
- Do not copy the line "Mockup with sample services and prices".
- Keep the existing header with the log in / account buttons (`#authShortcut`), `data.js`, `api.js` and `app.js`. Put the JavaScript in `app.js`, not inside `service.html`.
- Do not edit anything in `mockups/`.

**I approve these removals** (hard rule 1 OK, for the buy page only): the package cards (`#packages`), the quality tabs (`#tierTabs`), the "What's the difference?" link and modal (`#tierModal`), and the `app.js` code used only by them. Check with a search that nothing else uses a function before removing it, and list everything you removed.

1. **Form order**, inside the existing white card, same input style as the dashboard New Order form: Platform + Category (side by side), Service (full width), Link (full width), Average completion time (read-only, full width), Quantity + Charge (side by side), then a full-width "Buy Now" button. On mobile every field is full width, with no sideways scrolling.
2. **Platform, Category, Service** load from `GET /services`. Category and Service have a search box inside the dropdown, like the dashboard. Reuse the existing helpers (`groupsForPlatform`, `serviceFullText`, etc.) instead of copying them. Service stays disabled with "Choose a category first" until a category is picked. Changing Platform clears Category and Service; changing Category clears Service.
3. **After a service is picked**, show its details under the Service field: full name, price per 1000, min and max, start time, refill days. Only show values the API returns; never invent any.
4. **Link:** placeholder matches the chosen platform. Show an inline error if it is empty or not a valid link.
5. **Quantity:** a number box where the customer types any whole number. Disabled until a service is picked. Show "Min X – Max Y" under it. Below min, above max, empty or not a whole number → inline error and Buy Now stays disabled. No package buttons.
6. **Charge:** from `GET /services/{code}/quote?quantity=`, debounced 300 ms. Ignore late replies from an older service or quantity. Show $0.00 until service and quantity are valid. If the quote fails, show the error and keep Buy Now disabled.
7. **Buy Now, logged in:** `POST /orders` with an `Idempotency-Key`. Use ONE key per order attempt: reuse it on a double click or a retry of the same service + link + quantity, and make a new one only when one of those changes. On success go to `dashboard.html?placed=1#orders`. On 402 show "Not enough balance" with an "Add funds" link to `dashboard.html#wallet`. Show other backend errors inline.
8. **Buy Now, logged out:** keep the current flow: go to sign up with the service, quantity and link in the URL, then place the order after sign up. If that order fails, the customer returns to the buy page with service, link and the exact quantity they typed still filled in (any valid number, not only the old package sizes), plus the error.
9. **Links into the page keep working:** `?platform=` preselects the platform. `?service=` with an exact service code preselects platform, category and service. `?service=` with a type word such as `followers` preselects the platform and the matching category, and the customer picks the service.
10. **Empty and error states:** no services → "No services available yet" and a disabled form. `GET /services` fails → an error message with a Retry button.
11. **Tests** in `tests/test_static_site.py` (add, do not change existing ones): `/service.html` contains the platform, category, service, link, quantity and charge fields and no longer contains `id="packages"`, `id="tierTabs"` or `id="tierModal"`.
12. **Check it in a real browser** if you can, and report what you saw for: pick service → type 1234 → charge updates; quantity below min; logged-out Buy Now; phone width 390px. If you cannot open a browser, say so. Do not claim it was checked.
