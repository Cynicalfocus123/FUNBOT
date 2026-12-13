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

# TASK 20 — Add Funds page + Fund History (approved design)

Requires: tasks 01–19 (bundle 7 included). Build ON TOP of the existing deposit requests (`deposit_requests`, `POST /me/deposits`, `GET /me/deposits`, admin approve / reject). Do not create a second deposits table.

**APPROVED DESIGN (copy it exactly):** `mockups/add-funds/add-funds.html`. Open and read it first. Screenshots in the same folder: `1-add-funds.png`, `2-choose-method.png`, `3-fund-history.png`, `4-phone-add-funds.png`, `5-phone-history.png`. Copy its layout, spacing, colors, labels and tab design. Differences from the mockup:
- Its methods, minimums, bonuses and payments are SAMPLES. Do not copy the `M` / `H` sample data, the "F-10248" sample rows or the line "Mockup with sample payment methods, bonuses and payments". Everything comes from the API.
- Put the JavaScript in `app.js`, not inside the HTML. Do not edit anything in `mockups/`.

**No real payment gateway exists yet.** The owner has not chosen one. So:
- Only `manual` methods (e.g. bank transfer) can be used by customers now. A `gateway` method can be saved by an admin but can NOT be enabled until a gateway adapter exists: the API refuses with a clear message.
- NEVER add card number, CVV or bank login fields anywhere. Never build a fake "Pay" that pretends money was taken.

**I approve these removals** (hard rule 1 OK): the deposit pop-up (`#depositModal`, `#depositForm`) and the `app.js` code used only by it, once every "Deposit" / "Add Funds" button opens the new page instead. Check with a search before removing, and list what you removed.

1. **Migration (next version) — `payment_methods` table:** `id` PK, `code` TEXT UNIQUE NOT NULL, `name` TEXT NOT NULL, `description` TEXT, `icon` TEXT (a Font Awesome class), `kind` TEXT NOT NULL CHECK (kind IN ('manual','gateway')), `min_cents` INTEGER NOT NULL CHECK (min_cents >= 1), `bonus_bps` INTEGER NOT NULL DEFAULT 0 CHECK (bonus_bps BETWEEN 0 AND 2000), `instructions` TEXT (shown to the customer), `enabled` INTEGER NOT NULL DEFAULT 0, `sort_order` INTEGER NOT NULL DEFAULT 0, `created_at`, `updated_at`. Seed ONE row: `bank_transfer`, kind `manual`, min 2500, bonus 0, DISABLED, instructions "The admin has not added bank details yet." (an admin fills in the real details and enables it).
2. **Same migration — ADD columns to `deposit_requests`:** `public_id` TEXT UNIQUE (format `F-` + number, backfill existing rows), `method_code` TEXT NULL, `bonus_cents` INTEGER NOT NULL DEFAULT 0. Keep the old `method` column filled too (the method name), so old code keeps working.
3. **Customer API:** `GET /me/payment-methods` → enabled methods only (code, name, description, icon, kind, min_cents, bonus_bps, instructions), sorted. `POST /me/deposits` gains optional `method_code`: when given, the method must exist and be enabled (else 422), it must be `manual` (else 422 "This payment method is not available yet"), and `amount_cents` must be at least the method's `min_cents` AND the global `SMM_MIN_DEPOSIT_CENTS`. Store `method_code`, the method name in `method`, and a `public_id`. Old requests without `method_code` keep working. `GET /me/deposits` also returns `public_id`, `method_code`, `bonus_cents`.
4. **Bonus on approval:** when an admin approves a deposit whose method has `bonus_bps > 0`, add `floor(amount_cents * bonus_bps / 10000)` as a SECOND wallet transaction (kind `deposit`, note "Bonus for deposit F-…") in the SAME transaction as the approval, and store it in `bonus_cents`. The bonus percentage is read at approval time. Approving twice must still add nothing the second time.
5. **Admin API** (admin only, audit row for every change): `GET /admin/payment-methods`, `POST /admin/payment-methods`, `PATCH /admin/payment-methods/{code}` (any field above; enabling a `gateway` method → 409 "No payment gateway is connected yet"). No delete endpoint — disable instead. Admin deposit lists include `public_id`, method name and `bonus_cents`.
6. **Admin page:** in `admin.html` / `admin.js`, add a "Payment methods" sub-tab next to Deposits: a table plus an edit drawer with every field (instructions as a textarea), the enable toggle, and a clear note that gateway methods stay off until a gateway is connected.
7. **Add Funds view** (`#add-funds` in `dashboard.html` / `app.js`), exactly like the mockup: page title, the two pill tabs "Add Funds" and "Fund History" (`#add-funds/history` opens the second tab), the payment method picker (icon, name, description, min, "+X% bonus" badge), the "How it works" box, the amount field with $10 / $25 / $50 / $100 chips, the inline minimum message, the confirm checkbox, the Summary card (You pay, Bonus, Current balance, New balance) and the "Payment not showing?" card whose link opens `#support`.
8. **Manual method flow:** the button says "Continue". Clicking it shows the method's `instructions` (escaped; keep line breaks) and a "Transfer reference" field, then "Submit request" calls `POST /me/deposits` with `method_code`, `amount_cents` and the reference. On success: a toast "Request sent — your balance updates after we check it", then open the Fund History tab. Show backend errors inline. Disable the button while sending so a double click cannot create two requests.
9. **Rules on the page:** the button stays disabled until a method is chosen, the amount is at least that method's minimum and the box is ticked. The Summary's bonus line appears only when the method has a bonus, and says the bonus is added after approval. Money math uses integer cents only. Amounts like `10.005` are rejected.
10. **No methods enabled** → a friendly empty state ("Adding funds is not available yet — contact support") with a link to `#support`, and the form hidden. Methods fail to load → an error with a Retry button.
11. **Fund History tab:** data from `GET /me/deposits`, newest first. Desktop table columns: Payment ID, Date, Method, Paid, Bonus, Added to balance, Status. Phone: cards as in `5-phone-history.png`. Status labels: `pending` → Pending (amber), `approved` → Completed (green), `rejected` → Rejected (red), with the admin's note shown under a rejected payment. "Added to balance" is `amount + bonus` for approved, "—" otherwise. Filter pills with counts (All, Completed, Pending, Rejected) and a search box (payment ID or method).
12. **Navigation:** add "Add Funds" to the sidebar under Account & Billing (above Wallet). The sidebar "Deposit" button, the top-bar "Wallet" button's add-funds actions, "Add Funds" on the New Order card and every "Add funds" link from a 402 error open `#add-funds`.
13. **Tests:** backend tests in `tests/test_payment_methods.py`: disabled method rejected; gateway method can't be used or enabled; per-method minimum; public_id format; bonus added once on approval in the same transaction (and not on a second approval); admin-only routes return 403 for customers; audit rows written. Add to `tests/test_static_site.py`: `dashboard.html` no longer contains `id="depositModal"`.
14. **Check it in a real browser** if you can: manual method → amount below min → amount ok → submit → it appears as Pending in Fund History → approve it as admin → it shows Completed with the bonus; and the phone width 390px. If you cannot open a browser, say so. Do not claim it was checked.
