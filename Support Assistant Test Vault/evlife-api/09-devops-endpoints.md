# Devops Endpoints

This document covers the **devops API surface** — `src/devops/**`, mounted under `/v1/devops/*`. These are operational endpoints that trigger data syncs, cache warming, and external-rate refreshes. They are a distinct surface from the admin dashboard API (`src/*/admin/**`, documented elsewhere in this set): the admin API exists for CRUD operations performed by humans through EV Life's internal dashboard, while the devops API exists for machine-to-machine and cron-driven operations — environment-to-environment data snapshotting, Redis cache rebuilds, and scheduled external-rate updates. In practice these routes are called by internal tooling (Postman, cron jobs, or one environment calling another), not by the admin dashboard UI.

All five controllers share the same conventions described in [00-overview-and-conventions.md](00-overview-and-conventions.md):

- **Auth:** `ClerkAuthGuard` on every route — a valid Clerk session bearer token, or the `ADMIN_OVERRIDE_KEY` env var value as a bearer token. None of these routes declare `@Roles(...)`, so any authenticated Clerk user is sufficient; there is no role gating specific to devops.
- **Versioning:** NestJS URI versioning, `version: '1'` → every path below is prefixed `/v1`.
- **Response envelope:** all responses use the standard `{ "data": ... }` / `{ "errors": [...] }` shape via `ResponseService`.
- **Error handling:** all controllers are decorated `@UseFilters(SentryFilter)` — unhandled exceptions are reported to Sentry and converted into the standard error envelope (see 00-overview for `AtlasError` / `SchemaValidationError` handling).
- **No request bodies:** none of these endpoints accept a JSON request body (no `@ValidatedBody` usage anywhere in this module) — every POST is a bare trigger with no payload.

A recurring pattern across three of these endpoints (`incentive-sync`, `income-guideline-sync`, `vehicle-sync`) is **environment-to-environment snapshot sync**: `GET` returns a full dump of the relevant tables from *this* environment (intended to be read by another environment's sync job), and `POST` makes *this* environment pull the same `GET` payload from another environment (`SYNC_URL_EVLIFE_API`, authenticated with `ADMIN_OVERRIDE_KEY`) and replace its own local tables with it. The typical use is refreshing staging with production data. Because `SYNC_URL_EVLIFE_API` is a single configured URL, the direction of sync (which environment is "production" relative to the caller) is determined entirely by that env var's value in the calling environment — the code itself does not distinguish environments by name.

---

## POST /v1/devops/incentive-cache-warm

**Auth:** `ClerkAuthGuard` (Clerk session or `ADMIN_OVERRIDE_KEY`)

**Summary:** Rebuilds the Redis incentive and state caches from this environment's own database. Does **not** call any external API or another environment — it's a local cache rebuild, not a data sync.

**Path/query params:** none.

**Request body:** none.

**Example request:**
```
POST /v1/devops/incentive-cache-warm
Authorization: Bearer <clerk-session-token-or-admin-override-key>
```

**Response shape:**
```json
{ "data": true }
```

**Example response (200):**
```json
{ "data": true }
```

**Notable errors:** In practice this endpoint almost never returns an error envelope. It calls `IncentiveCacheService.warmIncentiveCacheWithDistributedLock()`, which internally wraps both the Redis lock acquisition and the warm work in its own `try/catch` and only logs failures (`this.logger.error(...)`) rather than rethrowing. The only way this endpoint returns an `errors` envelope is if something throws *before* that internal catch — effectively only a dependency-injection/guard-level failure (e.g. auth rejection returns `403` via `ClerkAuthGuard`, not the JSON error envelope).

**Notes:**
- Source of truth for the warm is **this environment's own Postgres database** (via Prisma), not an external API — it reads `incentive`, its full include tree (categories, links, condition groupings, non-stackable groups, etc.), and `state` rows, then writes them to Redis (`RedisService`).
- Concurrency is controlled by a **distributed Redis lock** (`incentive-cache:warm:lock`, 60-second TTL, acquired via `RedisService.acquireLock`). If another warm is already in progress (lock held), this call is a **silent no-op**: it returns `{ "data": true }` immediately without doing any work and without indicating that nothing happened.
- When the lock is acquired, it warms two things in sequence: `warmIncentiveCache()` (writes one Redis JSON entry per incentive under `incentiveCacheKey(id)`, plus a per-state index of active incentive IDs, seeding every state — including states with zero incentives — so lookups are always cache hits) and `warmStateCache()` (writes every state row keyed by state code).
- **Idempotent and safe to call repeatedly**, including concurrently — the lock ensures only one warm runs at a time, and a warm is a full overwrite (not additive), so re-running produces the same end state as long as the underlying DB hasn't changed.
- This same warm logic (`warmIncentiveCache()` + `warmStateCache()`, without the lock) also runs automatically once on application boot (`OnModuleInit`), so this endpoint is mainly useful for forcing a rewarm after data changes outside the normal publish flow, or after a Redis flush.
- Duration scales with the number of incentives and states in the DB — all Redis writes are dispatched in parallel (`Promise.all`), so it's typically fast (sub-second to a few seconds), bounded loosely by the 60s lock TTL.

---

## GET /v1/devops/incentive-sync

**Auth:** `ClerkAuthGuard`

**Summary:** Returns a full snapshot of every incentive-related table in this environment's database. This is the "source" side of the incentive sync pair — it's what another environment's `POST /v1/devops/incentive-sync` calls to pull data.

**Path/query params:** none.

**Request body:** none.

**Example request:**
```
GET /v1/devops/incentive-sync
Authorization: Bearer <clerk-session-token-or-admin-override-key>
```

**Response shape:**
```json
{
  "data": {
    "incentives": [ /* Incentive[] */ ],
    "incentiveLinks": [ /* IncentiveLink[] */ ],
    "incentiveSummaries": [ /* IncentiveSummary[] */ ],
    "incentiveFilingSteps": [ /* IncentiveFilingStep[] */ ],
    "incentiveConditionGroupings": [ /* IncentiveConditionGrouping[] */ ],
    "incentiveConditions": [ /* IncentiveCondition[] */ ],
    "nonStackableIncentiveGroups": [ /* NonStackableIncentiveGroup[] */ ],
    "nonStackableIncentiveGroupMembers": [ /* NonStackableIncentiveGroupMember[] */ ],
    "snifferDifferConfigurations": [ /* SnifferDifferConfiguration[] */ ]
  }
}
```

**Example response (200, truncated):**
```json
{
  "data": {
    "incentives": [{ "id": "abc123", "stateId": 6, "parentIncentiveId": null, "isPublished": true }],
    "incentiveLinks": [],
    "incentiveSummaries": [],
    "incentiveFilingSteps": [],
    "incentiveConditionGroupings": [],
    "incentiveConditions": [],
    "nonStackableIncentiveGroups": [],
    "nonStackableIncentiveGroupMembers": [],
    "snifferDifferConfigurations": []
  }
}
```

**Notable errors:** None specific to this handler — it's an unfiltered `findMany()` per table; failures would be generic DB-level errors surfaced via `SentryFilter`.

**Notes:** Pure read, no side effects. Every call returns the complete current table contents (no pagination, no filtering by `isDeleted`/`isPublished`) — payload size grows with the size of the incentive dataset. Safe to call any number of times.

---

## POST /v1/devops/incentive-sync

**Auth:** `ClerkAuthGuard`

**Summary:** Pulls the full incentive dataset from another environment (via `GET /v1/devops/incentive-sync` at `SYNC_URL_EVLIFE_API`) and **replaces every incentive-related table in this environment's database** with it.

**Path/query params:** none.

**Request body:** none.

**Example request:**
```
POST /v1/devops/incentive-sync
Authorization: Bearer <clerk-session-token-or-admin-override-key>
```

**Response shape:**
```json
{ "data": true }
```

**Example response (200):**
```json
{ "data": true }
```

**Notable errors:**
- Generic `Error` (500 via `SentryFilter`) if the `SYNC_URL_EVLIFE_API` or `ADMIN_OVERRIDE_KEY` env vars are not configured on this environment.
- Generic `Error` wrapping an `AtlasError` if the remote `GET` call fails outright (network error, non-2xx) — message prefixed `"Failed to fetch incentive data from production - ..."`.
- `AtlasError` (source `incentive-sync`) if the remote responds `200` but with a JSON:API `errors` envelope instead of `data`.
- Generic `Error` if the remote responded with no data at all.
- Generic `Error` if the payload's fields aren't arrays (basic shape validation before touching the DB).
- Generic `Error` — `"cycle detected in self-referential payload"` or `"references parent ... which is not present in the sync payload"` — thrown by the topological sort if `incentives` (parent/child via `parentIncentiveId`) or `incentiveConditionGroupings` (via `groupingId`) contain a cycle or a dangling parent reference.
- Any Prisma error during the transaction rolls the whole transaction back (nothing is partially written).

**Notes:**
- **This is a destructive full-table replace, not an incremental sync.** Inside a single Prisma interactive transaction (60s timeout, 10s max wait) it deletes all rows from `snifferDifferFailure`, `snifferDifferConfiguration`, `nonStackableIncentiveGroupMember`, `nonStackableIncentiveGroup`, `incentiveCondition`, `incentiveConditionGrouping`, `incentiveFilingStep`, `incentiveSummary`, `incentiveLink`, and `incentive` (in that FK-safe order), then bulk-inserts the pulled data back in, and finally resets three Postgres sequences (`incentive_links.id`, `incentive_filing_steps.id`, `non_stackable_incentive_group_members.id`) to `MAX(id)` so future inserts don't collide.
- Note that `snifferDifferFailure` is deleted but **never repopulated** — it isn't part of the sync payload at all, so any locally-accumulated sniffer/differ failure history is silently lost on every sync.
- Before writing, `incentives` and `incentiveConditionGroupings` are topologically sorted (`sortRecordsForSelfFkInsert`) so self-referencing parent rows (`parentIncentiveId`, `groupingId`) are inserted before their children — Postgres enforces self-FK constraints per-row even within a single multi-row `createMany`.
- **Not idempotent in the sense of preserving local state** — any incentive/link/condition/etc. that exists locally but not in the source environment's snapshot is deleted. Calling it twice back-to-back with an unchanged source produces the same end state both times (safe to retry), but calling it at all always overwrites local-only data.
- Duration depends on incentive dataset size; the 60s transaction timeout is a generous upper bound chosen for "real prod snapshot" sizes, not a normal expected runtime.
- Does **not** warm the Redis incentive cache as part of the sync — after a sync, `POST /v1/devops/incentive-cache-warm` should be called separately (or wait for the next app restart / natural cache-miss-triggered rewarm) to make the new data visible to cached reads.

---

## GET /v1/devops/income-guideline-sync

**Auth:** `ClerkAuthGuard`

**Summary:** Returns every `IncomeGuideline` row in this environment's database — the source side of the income guideline sync pair.

**Path/query params:** none.

**Request body:** none.

**Example request:**
```
GET /v1/devops/income-guideline-sync
Authorization: Bearer <clerk-session-token-or-admin-override-key>
```

**Response shape:**
```json
{ "data": [ /* IncomeGuideline[] */ ] }
```

**Example response (200, truncated):**
```json
{
  "data": [
    { "id": 1, "stateId": 6, "householdSize": 4, "incomeLimit": 98000, "customData": null }
  ]
}
```

**Notable errors:** None specific — unfiltered `findMany()`; DB failures surface as generic errors via `SentryFilter`.

**Notes:** Pure read, no side effects, no pagination. Safe to call repeatedly.

---

## POST /v1/devops/income-guideline-sync

**Auth:** `ClerkAuthGuard`

**Summary:** Pulls the full `IncomeGuideline` table from another environment (`GET /v1/devops/income-guideline-sync` at `SYNC_URL_EVLIFE_API`) and replaces this environment's `IncomeGuideline` table with it.

**Path/query params:** none.

**Request body:** none.

**Example request:**
```
POST /v1/devops/income-guideline-sync
Authorization: Bearer <clerk-session-token-or-admin-override-key>
```

**Response shape:**
```json
{ "data": true }
```

**Example response (200):**
```json
{ "data": true }
```

**Notable errors:**
- Generic `Error` if `SYNC_URL_EVLIFE_API` or `ADMIN_OVERRIDE_KEY` are unset.
- Generic `Error` wrapping the underlying failure if the remote `GET` call fails.
- `AtlasError` (source `income-guideline-sync`) if the remote responds with an `errors` envelope.
- Generic `Error` if the remote returned no data.
- Any Prisma error during the transaction rolls back the whole operation.

**Notes:**
- Single-table full-snapshot restore: deletes all `IncomeGuideline` rows, then bulk-inserts the pulled rows, inside one Prisma transaction (60s timeout, 10s max wait). No topological sort is needed (no self-referencing FK on this table).
- `customData` values of `null` are explicitly mapped to `Prisma.JsonNull` before insert (a JSON-column nuance — plain JS `null` and SQL `NULL` in a JSON column are represented differently in Prisma).
- After a successful sync, the method is decorated `@InvalidateCache(IncomeGuidelines_CacheKey)`, which deletes that key from the Nest `cache-manager` cache (a separate, in-memory/`CacheModule`-backed cache from the Redis-backed incentive cache used elsewhere) so subsequent reads through that cache layer see fresh data immediately rather than the previous TTL'd copy.
- Same non-idempotent-toward-local-state caveat as `incentive-sync`: any locally-only income guideline row not present in the source snapshot is deleted. Repeated calls against an unchanged source are safe/no-op-equivalent.
- Comment in source notes this endpoint is expected to be low-frequency ("admin-only and infrequent"), which is why the transaction timeout is set generously rather than tuned for hot-path latency.

---

## GET /v1/devops/vehicle-sync

**Auth:** `ClerkAuthGuard`

**Summary:** Returns a full snapshot of vehicle-related tables (body types, makes, partners, vehicles, vehicle trims) from this environment's database — the source side of the vehicle sync pair.

**Path/query params:** none.

**Request body:** none.

**Example request:**
```
GET /v1/devops/vehicle-sync
Authorization: Bearer <clerk-session-token-or-admin-override-key>
```

**Response shape:**
```json
{
  "data": {
    "bodyTypes": [ /* BodyType[] */ ],
    "makes": [ /* Make[] */ ],
    "partners": [ /* Partner[] */ ],
    "vehicles": [ /* Vehicle[] */ ],
    "vehicleTrims": [ /* VehicleTrim[] */ ]
  }
}
```

**Example response (200, truncated):**
```json
{
  "data": {
    "bodyTypes": [{ "id": 1, "name": "Sedan" }],
    "makes": [{ "id": 1, "name": "Tesla" }],
    "partners": [{ "id": 1, "name": "Example Dealer Group", "isEnabled": true }],
    "vehicles": [{ "id": "veh_1", "makeId": 1, "modelYear": 2025 }],
    "vehicleTrims": [{ "id": "trim_1", "vehicleId": "veh_1" }]
  }
}
```

**Notable errors:** None specific — unfiltered `findMany()` per table; DB failures surface as generic errors via `SentryFilter`.

**Notes:**
- Pure read, no side effects.
- **Note the asymmetry with the POST handler below**: this `GET` includes `makes` and `partners` in the payload, but `POST /v1/devops/vehicle-sync` does not consume, validate, delete, or recreate either of those two — see below. `makes` and `partners` are returned here but effectively ignored by the sync-in direction.

---

## POST /v1/devops/vehicle-sync

**Auth:** `ClerkAuthGuard`

**Summary:** Pulls vehicle data from another environment (`GET /v1/devops/vehicle-sync` at `SYNC_URL_EVLIFE_API`) and replaces this environment's `bodyType`, `vehicle`, and `vehicleTrim` tables with it.

**Path/query params:** none.

**Request body:** none.

**Example request:**
```
POST /v1/devops/vehicle-sync
Authorization: Bearer <clerk-session-token-or-admin-override-key>
```

**Response shape:**
```json
{ "data": true }
```

**Example response (200):**
```json
{ "data": true }
```

**Notable errors:**
- Generic `Error` if `SYNC_URL_EVLIFE_API` or `ADMIN_OVERRIDE_KEY` are unset.
- Generic `Error` wrapping the underlying failure if the remote `GET` call fails.
- `AtlasError` (source `vehicle-sync`) if the remote responds with an `errors` envelope.
- Generic `Error` if the remote returned no data.
- Generic `Error` if `bodyTypes`, `vehicles`, or `vehicleTrims` aren't arrays in the pulled payload (shape check — note `makes`/`partners` are not checked at all, consistent with them being ignored).
- Any Prisma error during the transaction rolls back the whole operation.

**Notes:**
- **Only three of the five tables in the `GET` payload are actually synced**: `bodyType`, `vehicle`, `vehicleTrim`. `makes` and `partners` are fetched and returned by the `GET` side but **silently dropped** by the `POST` side — they're present in `VehicleSyncDto` but never referenced in `refreshVehicleDataFromProduction()`. This means `Make` and `Partner` rows are never touched by this sync in either direction; they must be managed independently (e.g. via the admin vehicle/partner APIs). Treat this as effectively dead/vestigial fields in the DTO rather than a real part of the sync contract.
- Full-snapshot restore inside one Prisma transaction (60s timeout, 10s max wait): deletes `associatedVehicleTrimSlugs`, `vehicleTrim`, `vehicle`, `bodyType` (in that FK-safe order), then bulk-inserts `bodyType`, resets the `body_types.id` sequence, then bulk-inserts `vehicle` and `vehicleTrim`.
- `associatedVehicleTrimSlugs` is deleted as part of clearing FK dependents but, like `snifferDifferFailure` in the incentive sync, is **never repopulated** — it isn't part of the payload, so any locally-accumulated slug-redirect history is lost on every sync.
- Same non-idempotent-toward-local-state caveat as the other sync endpoints: locally-only `bodyType`/`vehicle`/`vehicleTrim` rows not present in the source are deleted; repeated calls against an unchanged source are safe/no-op-equivalent.

---

## GET /v1/devops/update-rates

**Auth:** `ClerkAuthGuard`

**Summary:** Synchronously triggers two external-data refresh jobs in sequence — electricity rates (from the EIA API) and average fuel prices (scraped + LLM-parsed from AAA) — updating per-state rates used elsewhere in the incentive/TCO calculations. Despite being a trigger-an-action endpoint, it is a `GET` (not `POST`) in this codebase.

**Path/query params:** none.

**Request body:** none.

**Example request:**
```
GET /v1/devops/update-rates
Authorization: Bearer <clerk-session-token-or-admin-override-key>
```

**Response shape:**
```json
{ "data": true }
```

**Example response (200):**
```json
{ "data": true }
```

**Notable errors:**
- If the `Job` row for `electricity-rate` or `fuel-price` doesn't exist in the `Job` table (`JobService.getJobByName` throws `"Job <name> not found"`), the error is **not caught** by the job-execution wrapper and propagates straight to `SentryFilter` as an error response — and because the two jobs run sequentially (`await`ed one after the other), if the electricity-rate job's lookup fails, the fuel-price job never runs at all.
- Business-logic failures **inside** a job's actual work (EIA API unreachable after retries, AAA scrape failing, Anthropic extraction failing, a target `State` row not found for a returned code/name) are caught internally per-job, logged, and recorded as a `Failed` job status + `JobLog` row + Slack notification — but **do not** make the HTTP call itself fail. The endpoint can return `{ "data": true }` even though one or both underlying rate updates failed; the only way to know is to check the `scheduled-tasks` Slack channel or the `Job`/`JobLog` records (surfaced via the admin API, not this endpoint).

**Notes:**
- Runs **synchronously and sequentially**: `ElectricityRate` job fully completes (or fails-and-is-caught) before the `FuelPrice` job starts. The HTTP response is only sent after both have finished, so this call can take a while — the electricity-rate job alone can make up to 6 sequential EIA API calls (one per each of the last 6 months, stopping at the first month with data, to work around EIA's reporting lag) each wrapped in `withRetry` (up to 3 attempts with short backoff on retryable network/5xx errors).
- **Electricity rate job**: calls `https://api.eia.gov/v2/electricity/retail-sales/data/` (residential sector, all 50 states + DC) using the `EIA_API_KEY` env var, then upserts one `ElectricRate` row per state (`centsPerKilowatthour`) — updates if a row for that state already exists, otherwise creates one.
- **Fuel price job**: scrapes `https://gasprices.aaa.com/todays-state-averages` via an internal web-scraper service to get markdown, then sends that markdown to Anthropic (`AnthropicService.getDataFromPrompt`) with a Zod-validated extraction schema to parse it into `{ state, regularFuelPrice }` pairs — i.e. **this job depends on an LLM call to parse a scraped page**, not a structured API. Results are upserted into `FuelPrice` per state (`regularPriceCents`, converted from dollars).
- Every job run (success or failure) is recorded: the `Job` row's `jobStatus`/`lastRunAt` is updated (`Running` → `Completed`/`Failed`), a `JobLog` row is created with `startedAt`/`endedAt`/`durationMs`/`errorMessage`, and a Slack message is posted to the `scheduled-tasks` channel summarizing success/failure and duration. This endpoint always runs jobs with `JobSource.Manual` (vs. `JobSource.Scheduled` used by the cron-triggered path elsewhere in the codebase), so job history distinguishes manual devops-triggered runs from automatic scheduled ones.
- **Idempotent in effect but not cheap**: calling it twice in a row just re-fetches and re-upserts current external data (existing per-state rows are updated in place, not duplicated), but each call makes real external API/scrape/LLM calls, so repeated calls have real cost and latency — this is not a cached or debounced trigger.
