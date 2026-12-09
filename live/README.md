# Social Media Service Panel — Backend

Order intake, URL resolution, a durable queue and a pluggable fulfilment layer
for a social-media service panel. Python 3.10+, async, SQLite (WAL).

This is the **orchestration and fulfilment-contract** half of the system: it
turns a submitted link into a validated target, schedules the work with
retries and leases, and hands it to a fulfilment provider you control.

> **Scope boundary.** This codebase deliberately contains **no** platform
> account farming, credential/session harvesting, CAPTCHA or SMS bypass, proxy
> rotation for detection evasion, or directives that drive engagement on
> accounts you do not operate. Those techniques violate the terms of every
> platform named here and are unlawful in several jurisdictions. Fulfilment is
> an adapter you implement against a legitimate provider (an authorised
> reseller API, a paid ads campaign, or your own operator) — the queue does not
> care which, and that is the point.

---

## Layout

```
app/
  config.py          Typed settings (SMM_* env vars, .env supported)
  db.py              Schema, migrations, async SQLite access, catalog seeds
  models.py          Enums, dataclasses, API schemas
  urlresolver.py     Link parsing + short-link expansion + SSRF guard
  queue_manager.py   enqueue / claim / heartbeat / retry / dead-letter
  worker.py          Worker pool, lease keeper, provider dispatch, audit log
  api.py             FastAPI app factory
  main.py            `python -m app.main`          -> API + embedded workers
  run_worker.py      `python -m app.run_worker`   -> workers only
  providers/
    base.py          ProviderAdapter contract + DeliveryResult
    manual.py        Default: operator fulfilment
    http_provider.py Generic signed-HTTP vendor client (opt-in)
    registry.py      provider_code -> adapter
tests/               27 tests: resolver table, queue semantics, API e2e
scripts/smoke_test.py  Live checks against a running instance
```

Data flow:

```
POST /orders
   └─ services lookup ─ target validation (quantity range)
        └─ UrlResolver.resolve()  ── short link expansion (allowlisted hosts)
             └─ orders row (pending) + order_events
                  └─ WorkerPool.claim()  ── UPDATE ... RETURNING, lease
                       └─ ProviderAdapter.deliver()
                            ├─ accepted            -> completed
                            ├─ accepted (deferred) -> awaiting -> /complete
                            └─ rejected / raised   -> retry with backoff
                                                      -> dead_letter
```

## Quick start

```bash
python -m pip install -r requirements.txt
cp .env.example .env

python -m app.main          # API on http://127.0.0.1:8099 with embedded workers
# or split the roles:
python -m app.run_worker
uvicorn app.api:app --host 127.0.0.1 --port 8099
```

```bash
curl -s localhost:8099/services
curl -s -X POST localhost:8099/orders \
  -H 'content-type: application/json' \
  -H 'idempotency-key: demo-1' \
  -d '{"service_code":"ig_followers","target":"https://www.instagram.com/some.user/?igshid=x","quantity":250}'
curl -s localhost:8099/orders/<id>/events
curl -s -X POST localhost:8099/orders/<id>/complete
```

Run the checks:

```bash
python -m unittest discover -s tests -t .     # 27 tests, no network
python scripts/smoke_test.py --base-url http://127.0.0.1:8099
```

## API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/healthz` | Liveness plus per-adapter health |
| GET | `/services` | Enabled catalog |
| POST | `/orders` | Create order → `202`; `200` on idempotent replay |
| GET | `/orders?status=&platform=&limit=&offset=` | Filterable list |
| GET | `/orders/{id}` | Single order |
| GET | `/orders/{id}/events` | Audit trail |
| POST | `/orders/{id}/cancel` | `409` unless pending/awaiting |
| POST | `/orders/{id}/complete` | Operator confirmation for `awaiting` |
| GET | `/stats` | Counts by status, oldest pending timestamp |

`Idempotency-Key` (or `external_ref`) makes submission safe to retry: the same
key returns the original order instead of creating a duplicate.

Error mapping: unknown service → `404`, disabled service or illegal state
transition → `409`, bad link / wrong target kind / quantity out of range →
`422`.

## URL resolution

`UrlResolver` handles all five platforms, both `www.` and `m.` hosts, pasted
text with surrounding prose, scheme-less input, and tracking-parameter noise:

* Instagram: `/p/`, `/reel/`, `/reels/`, `/tv/`, `/stories/`, profile
* TikTok: `/@user/video/{id}`, `/@user`, legacy `/v/{id}.html`
* YouTube: `watch?v=`, `youtu.be`, `/shorts/`, `/embed/`, `/live/`,
  `/channel/UC…`, `/@handle`, `/c/`, `/user/`, playlists
* X/Twitter: `/{user}/status/{id}`, `/i/status/{id}`, profiles (reserved
  paths rejected)
* Facebook: `/{page}/posts/{id}`, `permalink.php`, `photo.php`, `/groups/…`,
  `/videos/`, `/watch?v=`, `profile.php?id=`, page slugs

Short links (`vm.tiktok.com`, `t.co`, `fb.watch`, `bit.ly`, plus platform
`/share/` paths) are expanded over HTTP with a hop limit, a shortener allowlist
and a public-address guard, so a redirect cannot reach loopback, private or
link-local addresses. Expansion can be disabled entirely
(`SMM_ALLOW_URL_EXPANSION=false`) for fully offline parsing.

## Queue semantics

* **Claim** is atomic: `BEGIN IMMEDIATE` + `UPDATE … RETURNING` means one
  worker owns an order, and `attempts` increments exactly once per claim.
* **Leases** expire after `SMM_CLAIM_LEASE_SECONDS`; the reaper requeues
  orphans (a crashed worker cannot strand work). Long deliveries renew their
  lease from a background task.
* **Backoff** is exponential with full jitter in `[50%, 100%]` of the ceiling,
  capped at `SMM_BACKOFF_CAP_SECONDS`; the ceiling doubles per attempt.
* **Terminal states**: `completed`, `cancelled`, `failed` (non-retryable
  rejection) and `dead_letter` (retries exhausted) — the last one is the queue
  telling you a human needs to look.
* Every transition writes an `order_events` row; worker activity is mirrored
  into `execution_log`.

## Fulfilment adapters

Implement `ProviderAdapter.deliver(order, service) -> DeliveryResult`:

```python
class MyVendor(ProviderAdapter):
    code = "myvendor"

    async def deliver(self, order: Order, service: Service) -> DeliveryResult:
        ref = await self._client.create(...)     # your legitimate integration
        return DeliveryResult.ok(ref, deferred=True)
```

Register it in `AdapterRegistry.from_settings`, point the catalog row's
`provider_code` at it, and the queue picks it up. Raise `ProviderError(msg,
retryable=False)` for permanent rejections so the order leaves the retry loop
immediately. `DeliveryResult.deferred=True` parks the order in `awaiting`
until `POST /orders/{id}/complete`.

The bundled `http` adapter is a reference client for a provider exposing
`POST /orders` and `GET /orders/{id}`; it activates only when
`SMM_PROVIDER_BASE_URL` and `SMM_PROVIDER_API_KEY` are set.

## Schema

`orders` (work item, status machine), `order_events` (per-order audit),
`execution_log` (worker activity), `services` (catalog + price + provider),
`providers` (adapter registry), `schema_version`. Indexes cover the claim path
(`status, next_attempt_at, priority DESC, id`), platform reporting, and the
unique idempotency key.

## Production notes

1. Keep `/orders` behind your own authentication/billing layer; set
   `SMM_ADMIN_API_KEY` to protect operator endpoints.
2. SQLite in WAL mode comfortably handles a single-node panel. Move to
   PostgreSQL when you scale workers across hosts — the SQL is deliberately
   portable, and `QueueManager` is the only place that needs porting.
3. Schedule `Database.prune_logs()` and `QueueManager.purge_terminal()` from a
   cron-style task to bound table growth.
4. Put the API behind TLS, and validate/sanitise `external_ref` against your
   own customer IDs if you use it for idempotency.
5. Watch `dead_letter` counts — they are the signal that a provider contract or
   a catalog mapping is wrong, not that orders should be retried forever.
