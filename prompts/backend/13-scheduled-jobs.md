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

# TASK 13 — Scheduled jobs

Requires: tasks 01–12. No new pip packages — use asyncio.

1. **Scheduler** `app/scheduler.py`: a small asyncio loop that runs registered jobs at fixed intervals. Each job has a name, an interval and a lock so the same job never runs twice at the same time; exceptions are logged and do not stop the loop. Start it in the app lifespan when new setting `SMM_RUN_SCHEDULER=true` (default true), and add `python -m app.run_scheduler` to run it as its own process.
2. **One runner across processes:** migration v11 table `job_runs` (`name` PK, `locked_by`, `locked_until`, `last_started_at`, `last_finished_at`, `last_status`, `last_error`). A job only runs if it can take the row lock (`UPDATE ... WHERE locked_until < now`), so two processes never run the same job at once.
3. **Jobs and default intervals** (each interval is a setting): provider status polling `poll_open_orders()` every 2 min; provider balance check every 30 min; service/price sync for each enabled provider every 6 h; notification sender `run_once()` every 30 s; referral `release_due_commissions()` every 1 h; drip-feed — start the next run of drip-feed orders when due, every 1 min; daily cleanup: `prune_logs(30)`, `prune_audit(365)`, `purge_terminal(90)`, delete expired sessions, delete `sent` notifications older than 30 days.
4. **Stuck-order watchdog** every 15 min: orders in `awaiting` longer than new setting `SMM_STUCK_AWAITING_HOURS` (default 48) → write an audit row and an admin notification (once per order). Do NOT auto-refund.
5. **Admin endpoints:** `GET /admin/jobs` (from `job_runs`); `POST /admin/jobs/{name}/run` (run now; 409 if already running).
6. **Tests** in `tests/test_scheduler.py` with an injectable clock: a job runs at its interval; a failing job does not stop the others; two schedulers on one database → the job runs only once; manual run returns 409 while running; cleanup deletes only old rows.
