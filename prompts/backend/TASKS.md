# Backend build plan — task list

One prompt = one task. Paste them **in order**, one at a time.
Each prompt file is self-contained (hard rules + context + task + "report back" checklist).

## Routine for every task

1. Source Control is empty (commit first if not).
2. Paste the prompt file's contents into DeepSeek.
3. Wait until it finishes.
4. Check its "DONE / NOT DONE" table — anything NOT DONE → send:
   `Finish the NOT DONE items from your table. Same rules.`
5. Check Source Control: no **D** (deleted) files, no files outside what the task lists.
6. Ask Claude to review → if good, commit with the task number (e.g. `task 03 wallet`).
7. Tick the box below.

## Step 0 — set up (you do this, not DeepSeek)

- [x] Install Python 3.12 from python.org (tick **"Add python.exe to PATH"** in the installer).
- [x] Restart VS Code, then in the terminal: `python --version`
- [x] `python -m pip install -r requirements.txt`
- [x] `python -m pip install -r requirements-dev.txt` — `httpx2` was checked (2026-12-09): it is the
      real Pydantic-maintained successor of `httpx` (pypi.org/project/httpx2, github.com/pydantic/httpx2).
- [x] Run the existing tests: `python -m unittest discover -s tests -t .` → all pass.

## Phase 1 — Accounts and money (do these first, everything else depends on them)

- [x] **01** Database migrations + users / sessions / wallet tables — `01-migrations-users-wallet.md`
- [x] **02** Sign up / log in / log out / roles — `02-auth.md`
- [x] **03** Wallet: charge orders, refunds, deposit requests, "my orders" — `03-wallet-orders.md`
- [x] **04** Audit log (who changed what) — `04-audit-log.md`

## Phase 2 — Catalog and providers

- [x] **05** Service catalog & pricing engine (tiers, refill, drip-feed, reseller price, bulk discount) — `05-catalog-pricing.md`
- [x] **06** Provider API sync (import services/prices, send orders, poll status, fallback) — `06-provider-sync.md`

## Phase 3 — Running the business

- [x] **07** Admin API (users, balances, ban, services, orders, deposits) — `07-admin-api.md`
- [x] **08** Support tickets — `08-tickets.md`
- [x] **09** Analytics & reports (revenue, profit, CSV export) — `09-analytics.md`

## Phase 4 — Growth and automation

- [x] **10** API keys + reseller API + rate limiting — `10-api-keys-rate-limit.md`
- [x] **11** Notifications (email + webhooks) — `11-notifications.md`
- [x] **12** Referral / affiliate commissions — `12-referrals.md`
- [x] **13** Scheduled jobs (status sync, price sync, cleanup) — `13-scheduled-jobs.md`

## Phase 5 — Connect the website to the backend

- [x] **14** Serve the site from FastAPI + real login/sign-up/wallet — `14-frontend-auth-wallet.md`
- [x] **15** Real services, New Order and Orders pages — `15-frontend-orders.md`
- [x] **19** Buy page: select service, link, quantity (replaces fixed packages) — `19-buy-page-form.md` (do after bundle 6, before bundle 7)
- [x] **18** API dashboard backend: per-key usage stats, docs, connection test — `18-api-dashboard-backend.md` (done first in bundle 7)
- [x] **16** Admin panel pages — `16-frontend-admin.md`
- [x] **17** Support, Affiliate and API pages for customers — `17-frontend-support-affiliate-api.md`
- [x] **20** Add Funds page + Fund History (approved design, manual methods until a gateway is chosen) — `20-add-funds.md` (after bundle 7)
- [x] **21** Admin support search: same IDs as the customer, search by user / order / payment / wallet ID — `21-admin-support-search.md`
- [x] **22** Admin: replace every side panel with a full page (user, order, payment, service edit, payment method edit, ticket) — `22-admin-full-pages.md` (after 21)
- [x] **24** Admin-side fulfilment control: start / stop the order runner and dispatch due orders from the panel
- [ ] **25** Free test orders (`SMM_TEST_MODE`, quantity 0 runs the pipeline for free) + expanded catalog (6 new services incl. Snapchat link parsing) — `tests/test_free_orders.py`

## Decisions still open (yours)

- **Real payments:** task 03 only creates *deposit requests* that an admin approves. Pick a payment
  provider (e.g. Stripe, PromptPay QR, crypto processor) before going live — it becomes its own task.
- **Upstream provider:** task 06 builds the standard SMM-panel provider API (`action=services/add/status/balance`).
  You need an account with a provider you trust before real orders can be fulfilled.
- **Fake numbers on the landing page** (3.4M orders, 300,000+ users, named reviews) must be replaced
  with real data before launch.
