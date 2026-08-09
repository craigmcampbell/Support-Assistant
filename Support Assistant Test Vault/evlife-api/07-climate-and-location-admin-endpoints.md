# Climate Admin & Location Endpoints

This document covers two admin-facing modules: **Climate Admin** (`src/climate/admin/**`), which manages the reference data and background jobs behind the climate/incentive calculators (state electric rates, state fuel prices, and the jobs that keep them fresh), and **Location** (`src/location/admin/**` plus one non-admin controller), which manages geographic reference data — cities, counties, utilities, zip codes, and air quality districts — used to resolve a user's location to the incentives they're eligible for.

Both modules follow the conventions in [00-overview-and-conventions.md](00-overview-and-conventions.md): NestJS URI versioning (`/v1` prefix), the `{ data: ... }` / `{ errors: [...] }` response envelope via `ResponseService`, and `SentryFilter` translating unhandled exceptions into that envelope. Two error shapes recur throughout this doc:

- **Validation errors** (from `@ValidatedBody`/`@ValidatedParam` + Zod) throw `SchemaValidationError`, which `SentryFilter` turns into **`400`** with `title: "Schema Validation Error"` and a field-path `detail` message (e.g. `"jobName is required"`).
- **Plain `Error` throws** from services (e.g. "not found", "already exists") are *not* NestJS `HttpException`s, so `SentryFilter` falls through to its generic branch and returns **`500`** with `title: "Internal Server Error"` and `detail` set to the raw error message — there is no `404` for "not found" cases anywhere in these two modules.

## Climate Admin

All three controllers here (`JobRunnerController`, `JobController`, `StateController` in `src/climate/admin/`) are guarded by `ClerkAuthGuard` with no `@Roles(...)` decorator on any handler — so any authenticated Clerk user (or a request bearing the `ADMIN_OVERRIDE_KEY`) can call them; there is no additional role gate beyond "authenticated admin-dashboard user." This surface backs the admin dashboard's climate-data screen: triggering/monitoring the jobs that fetch electric rates and fuel prices, and viewing the resulting per-state data.

### `POST /v1/climate/admin/job-runner`

**Auth:** `ClerkAuthGuard`, no `@Roles` (any authenticated Clerk user).

**Summary:** Synchronously triggers one of the two climate data-refresh jobs and waits for it to finish before responding.

**Body** (`jobRunnerRequestDtoSchema`, `src/climate/interfaces/job-runner.interface.ts`):

```json
{
  "jobName": "electricity-rate",
  "jobSource": "MANUAL"
}
```

- `jobName`: `"electricity-rate" | "fuel-price"` (`JobName` enum, `src/climate/job/job.enum.ts`) — required.
- `jobSource`: `"MANUAL" | "SCHEDULED"` (`JobSource` enum) — required. In practice this endpoint is invoked by admin-dashboard "run now" actions (`MANUAL`) or scheduler tooling (`SCHEDULED`); the controller doesn't restrict which source can be sent.

**Example response:**

```json
{ "data": true }
```

**Notable errors:**
- Missing/invalid `jobName` or `jobSource` → `400` Schema Validation Error.
- If the resolved job name somehow doesn't map to a `JobConfig` (shouldn't happen given the Zod enum) → `500`, `"Job {jobName} not found"`.
- If no `Job` row exists in the DB for that `jobName` → `500`, `"Job {jobName} not found"` (thrown by `JobService.getJobByName`).
- Any failure inside the underlying job (EIA API error, scrape/LLM failure) does **not** surface as an HTTP error — see Notes.

**Notes (non-obvious behavior):**
- The controller `await`s `JobRunnerService.runJob(...)` end-to-end (`src/climate/job/job-runner/job-runner.service.ts`), so the HTTP request blocks until the whole job finishes. This can be slow, especially for `fuel-price`.
  - `jobName: "electricity-rate"` → `ElectricRateService.updateElectricRates()` (`src/climate/job/electric-rate/electric-rate.service.ts`): calls the EIA (U.S. Energy Information Administration) API for average residential electricity price by state, matches each result to a `State` row by `code`, and upserts `ElectricRate.centsPerKilowatthour`.
  - `jobName: "fuel-price"` → `FuelPriceJobService.updateAverageFuelPricesByState()` (`src/climate/job/fuel-price-job/fuel-price-job.service.ts`): scrapes `https://gasprices.aaa.com/todays-state-averages` via `WebScraperService`, feeds the scraped markdown to `AnthropicService.getDataFromPrompt` with a Zod schema to extract structured `{state, regularFuelPrice}` data, matches states by name (with a `"District of Columbia"` → `"Washington D.C."` alias), and updates `FuelPrice.regularPriceCents`.
  - Regardless of job outcome, the service sets the `Job.jobStatus` to `RUNNING` then `COMPLETED`/`FAILED`, writes a `JobLog` row (`startedAt`, `endedAt`, `durationMs`, `errorMessage`), and posts a Slack message to the `scheduledTasks` channel (⚡/⛽︎ on success, ❌ on failure) via `SlackService`. **A job failure inside `config.runJob()` is caught internally** — the endpoint still returns `{ "data": true }` with `200`; check `GET /v1/climate/admin/job` or Slack to see if it actually failed.
  - States not present in the DB are skipped with a logged error, not a thrown exception — partial data updates are possible.

### `GET /v1/climate/admin/job`

**Auth:** `ClerkAuthGuard`, no `@Roles`.

**Summary:** Lists all climate jobs (currently `electricity-rate` and `fuel-price`) with status and recent run history.

**Params:** none.

**Example response:**

```json
{
  "data": [
    {
      "id": 1,
      "jobName": "electricity-rate",
      "jobStatus": "COMPLETED",
      "lastRunAt": "2026-08-07T06:00:00.000Z",
      "jobLogs": [
        {
          "apiResponse": "",
          "dateRun": "2026-08-07T06:00:12.000Z",
          "durationMs": 12345,
          "errorMessage": null,
          "jobSource": "SCHEDULED"
        }
      ]
    },
    {
      "id": 2,
      "jobName": "fuel-price",
      "jobStatus": "FAILED",
      "lastRunAt": "2026-08-06T06:00:00.000Z",
      "jobLogs": []
    }
  ]
}
```

**Notes:**
- Jobs are ordered `jobName asc`; each job includes only its **5 most recent** `JobLog` rows, ordered `startedAt desc` — no pagination, no way to fetch older logs via this endpoint.
- `jobLogDto.apiResponse` is currently always `""` — `JobRunnerService.finalizeJob` has a `// TODO - add the api response` and never populates it.
- `jobStatus` values: `PENDING | RUNNING | COMPLETED | FAILED` (`JobStatus` enum). A job stuck at `RUNNING` typically means a prior invocation crashed the process before reaching the `finally`-equivalent status update (there's no try/finally around `updateJobStatus`, just explicit calls in both the success and catch paths of `executeJob`).

### `GET /v1/climate/admin/state`

**Auth:** `ClerkAuthGuard`, no `@Roles`.

**Summary:** Returns every state with its current average electric rate and fuel price, plus the last-run timestamps of the two climate jobs.

**Params:** none.

**Example response:**

```json
{
  "data": {
    "lastElectricRateRun": "2026-08-07T06:00:12.000Z",
    "lastFuelPriceRun": "2026-08-06T06:04:41.000Z",
    "stateAndRates": [
      {
        "id": 1,
        "code": "CA",
        "name": "California",
        "averageCentsPerKilowattHour": 29.5,
        "averageFuelPriceCents": 468.2
      }
    ]
  }
}
```

**Notes:**
- `lastElectricRateRun`/`lastFuelPriceRun` come from the `Job` table's `lastRunAt` for `jobName === 'electricity-rate'` / `'fuel-price'` respectively (not from `JobLog`), so they reflect the last attempt regardless of whether it succeeded.
- A state with no `ElectricRate`/`FuelPrice` row yet returns `0` for that field rather than `null`.
- This is a read-only reference-data view — there's no endpoint in this controller to edit a state's rate directly; rates only change via the job-runner endpoint above (or directly in the DB).

## Location

These controllers manage the geographic reference tables (`State`, `ZipCode`, `Utility`, `AirQualityDistrict`, plus city/county values derived from `ZipCode` rows) that the incentive engine uses to resolve a user's ZIP/city/county to eligible utilities, air quality districts, and state-level programs. Four of the five location controllers documented below are true admin endpoints under `src/location/admin/**`; the fifth, `src/location/state/state.controller.ts`, is **not** under `admin/` and uses a different, much less restrictive guard — see its section below.

### `GET /v1/location/admin/air-quality-district/:stateId`

**Auth:** `ClerkAuthGuard`, no `@Roles`.

**Summary:** Lists all air quality districts for a state (air districts are used for California-style, district-specific EV incentive eligibility).

**Path params:** `stateId` (numeric `State.id`, passed as a string and parsed with `parseInt`; not Zod-validated).

**Example request:** `GET /v1/location/admin/air-quality-district/5`

**Example response:**

```json
{
  "data": [
    { "id": 12, "name": "South Coast AQMD", "stateId": 5 }
  ]
}
```

**Notes:**
- Results are ordered `name asc`.
- The controller defensively coerces `stateId` to `0` if the DB value is null/falsy (`aqd.stateId || 0`) before returning — in practice `stateId` is a required int column, so this branch is effectively dead code today.
- Invalid/non-numeric `stateId` (e.g. `/air-quality-district/abc`) → `parseInt` yields `NaN`; Prisma's `where: { stateId: NaN }` returns an empty result set (`{ "data": [] }`), not an error.

### `GET /v1/location/admin/city/:stateId`

**Auth:** `ClerkAuthGuard`, no `@Roles`.

**Summary:** Returns the distinct list of city names on file for a state.

**Path params:** `stateId` (numeric, `parseInt(stateId, 10)`).

**Example response:**

```json
{ "data": [{ "id": "Los Angeles", "name": "Los Angeles" }, { "id": "San Diego", "name": "San Diego" }] }
```

**Notes:**
- There is no `City` table — this is `SELECT DISTINCT city FROM zip_codes WHERE state_id = ? AND is_deleted = false AND city <> ''`, trimmed and sorted `asc`. Because there's no dedicated ID, `id` and `name` are both set to the city string itself (shape is the generic `Lookup` = `{ id: number | string, name: string }`, `src/vehicle/interfaces/lookup.interface.ts`).
- Soft-deleted zip codes (`isDeleted: true`) are excluded, so a city only appears if at least one active zip code references it.

### `GET /v1/location/admin/county/:stateId`

**Auth:** `ClerkAuthGuard`, no `@Roles`.

**Summary:** Returns the distinct list of county names on file for a state. Structurally identical to the city endpoint above, just keyed on `ZipCode.county` instead of `ZipCode.city`.

**Path params:** `stateId` (numeric, `parseInt(stateId, 10)`).

**Example response:**

```json
{ "data": [{ "id": "Orange County", "name": "Orange County" }] }
```

**Notes:** Same caveats as the city endpoint: no dedicated `County` table, `id === name`, excludes soft-deleted zip codes and empty-string counties, sorted `asc`.

### `GET /v1/location/admin/utility/:stateId`

**Auth:** `ClerkAuthGuard`, no `@Roles`.

**Summary:** Lists all utility companies registered for a state.

**Path params:** `stateId` (numeric, `parseInt(stateId)`).

**Example response:**

```json
{
  "data": [
    { "id": 7, "name": "Pacific Gas & Electric", "stateId": 5 }
  ]
}
```

**Notes:**
- Backed by a real `Utility` table (`prisma.utility.findMany({ where: { stateId } })`), ordered `name asc`. Unlike city/county, utilities are first-class rows with their own numeric `id`.
- The controller coerces a null `stateId` on the returned record to `0`, same defensive pattern as the air-quality-district controller.
- `UtilityService` also has an unused-by-this-controller `getUtilitiesByZipCode` method (throws a plain `Error('Zip code not found')` if the zip doesn't exist) — not exposed here, but worth knowing if you see it referenced elsewhere (e.g. the public API's location-by-zip lookup).

### `GET /v1/location/admin/zip-code/:zipCode`

**Auth:** `ClerkAuthGuard`, no `@Roles`.

**Summary:** Fetches full detail for a single zip code, including its resolved state, air quality district, default utility, and all associated utilities.

**Path params:** `zipCode` — validated via `@ValidatedParam('zipCode', zipCodeSchema)`, which just requires a string (not necessarily numeric at this layer).

**Example request:** `GET /v1/location/admin/zip-code/02101`

**Example response:**

```json
{
  "data": {
    "id": 481,
    "zipCode": "02101",
    "city": "Boston",
    "county": "Suffolk",
    "state": "MA",
    "stateId": 21,
    "airQualityDistrictId": null,
    "airQualityDistrict": null,
    "defaultUtilityId": 33,
    "utility": "Eversource",
    "utilityIds": [33, 40],
    "utilities": ["Eversource", "National Grid"],
    "latitude": 42.3588,
    "longitude": -71.0567,
    "isDeleted": false
  }
}
```

**Notable errors:**
- Non-numeric-looking `zipCode` (fails `Number.isFinite` inside `formatZipCode`, though the service doesn't actually guard `getByZipCode` the way it guards `addZipcode`/`updateZipcode`) → looked up as `NaN`, not found → `500` `"Zipcode {zipCode} not found"`.
- Zip code not on file, or soft-deleted (`isDeleted: true` rows are excluded from the lookup) → `500` `"Zipcode {zipCode} not found"`.

**Notes:**
- Leading zeros are handled explicitly: `zipCode` is parsed to an int for lookup (so `"02101"` and `"2101"` both match), and the response re-pads it back to 5 digits with `padStart(5, '0')`.
- `utilities`/`utility` are derived: `utility` is the `defaultUtility` name (or `null`), `utilities` is the full list of names from the `ZipCodeUtility` join table (or `null` if empty) — these are two different relations (one default utility vs. potentially many associated utilities).

### `POST /v1/location/admin/zip-code`

**Auth:** `ClerkAuthGuard`, no `@Roles`.

**Summary:** Creates a new zip code record and its utility associations.

**Body** (`addZipcodeSchema` = `baseZipcodeSchema` minus `id`, `src/location/interfaces/zip-code.interface.ts`):

```json
{
  "zipCode": "94105",
  "city": "San Francisco",
  "county": "San Francisco",
  "stateId": 5,
  "airQualityDistrictId": 12,
  "defaultUtilityId": 7,
  "utilityIds": [7, 9],
  "latitude": 37.7897,
  "longitude": -122.3942,
  "isDeleted": false
}
```

- Required: `city`, `stateId`, `zipCode` (`number | string`), `isDeleted` (boolean).
- Optional/nullable: `airQualityDistrictId`, `county`, `defaultUtilityId`, `latitude`, `longitude`, `utilityIds` (array of utility IDs).

**Example response:** the created `ZipCode` Prisma row (raw model shape, not `GetZipcodeResponseDto` — no `utilities`/`state` names expanded here):

```json
{
  "data": {
    "id": 5001,
    "zipCode": 94105,
    "city": "San Francisco",
    "county": "San Francisco",
    "stateId": 5,
    "airQualityDistrictId": 12,
    "defaultUtilityId": 7,
    "latitude": 37.7897,
    "longitude": -122.3942,
    "isDeleted": false
  }
}
```

**Notable errors:**
- Missing required fields → `400` Schema Validation Error.
- `zipCode` doesn't parse to a finite number → `500` `"Invalid zip code: {zipCode}"`.
- A `ZipCode` already exists with that numeric value → `500` `"Zipcode {zipCode} already exists"`.

**Notes:**
- Runs in a Prisma `$transaction`: creates the `ZipCode` row, then bulk-inserts `ZipCodeUtility` rows for each (de-duplicated) entry in `utilityIds`. If `utilityIds` is omitted or empty, no join rows are created (the zip code can still have a `defaultUtilityId` without being in the general `utilityIds` list — they're independent).
- The response's `zipCode` field is the **raw integer** (`94105`), unlike the `GET :zipCode` endpoint which returns a zero-padded string — callers need to handle this inconsistency.

### `PUT /v1/location/admin/zip-code`

**Auth:** `ClerkAuthGuard`, no `@Roles`.

**Summary:** Updates an existing zip code record (full-record update, id in body).

**Body** (`editZipcodeSchema` = `baseZipcodeSchema`, same shape as `POST` plus a required `id`):

```json
{
  "id": 5001,
  "zipCode": "94105",
  "city": "San Francisco",
  "county": "San Francisco",
  "stateId": 5,
  "airQualityDistrictId": 12,
  "defaultUtilityId": 9,
  "utilityIds": [9],
  "latitude": 37.7897,
  "longitude": -122.3942,
  "isDeleted": false
}
```

**Example response:** updated `ZipCode` row, same raw shape as `POST`.

**Notable errors:**
- Missing/invalid fields → `400` Schema Validation Error.
- `zipCode` not a finite number → `500` `"Invalid zip code: {zipCode}"`.
- Non-existent `id` → Prisma throws (record-not-found error), surfaced as `500` Internal Server Error with Prisma's error message (not a friendly "not found" string like the other handlers).

**Notes (important, non-obvious):**
- Utility associations are **only touched if `utilityIds` is present in the request body at all** (`dto.utilityIds !== undefined`). Sending a body **without** `utilityIds` leaves existing `ZipCodeUtility` links untouched. Sending `utilityIds: []` explicitly **deletes all** existing links. Sending a non-empty array replaces the full set (delete-all-then-recreate inside the same transaction).
- This is a full-record `PUT`, not a `PATCH` — every field in `baseZipcodeSchema` (including `isDeleted`) must be supplied, so this endpoint can also be used to restore a soft-deleted zip code by sending `isDeleted: false` (as an alternative to nothing being provided for that on `DELETE`, which only ever sets it `true`).

### `DELETE /v1/location/admin/zip-code/:id`

**Auth:** `ClerkAuthGuard`, no `@Roles`.

**Summary:** Soft-deletes a zip code (sets `isDeleted: true`; does not remove the row or its utility associations).

**Path params:** `id` (numeric `ZipCode.id`; read via plain `@Param('id')` and `Number(id)` — **not** Zod-validated, unlike the other zip-code path param).

**Example response:** `{ "data": true }`

**Notable errors:**
- Non-numeric `id` → `Number(id)` is `NaN` → Prisma `findUnique({ where: { id: NaN } })` returns `null` → `500` `"Zipcode not found with id NaN"`.
- Non-existent `id` → `500` `"Zipcode not found with id {id}"`.

**Notes:** This is a soft delete only — the record and its `ZipCodeUtility` rows remain in the DB and are simply excluded from the other read endpoints' `isDeleted: false` filters. Use `PUT` with `isDeleted: false` to reverse it.

### `GET /v1/location/admin/zip-code/by-state/:stateId`

**Auth:** `ClerkAuthGuard`, no `@Roles`.

**Summary:** Lightweight lookup list of active zip codes for a state (id + zero-padded zip string), for populating a dropdown.

**Path params:** `stateId` (numeric, `Number(stateId)`).

**Example response:**

```json
{
  "data": [
    { "id": 481, "name": "02101" },
    { "id": 482, "name": "02102" }
  ]
}
```

**Notes:** Excludes soft-deleted zip codes; ordered `zipCode asc`; `name` is the zero-padded 5-digit string, matching how zip codes are normally displayed.

### `GET /v1/location/state` and `GET /v1/location/state/lookup`

**Auth: differs from every other endpoint in this document.** `src/location/state/state.controller.ts` lives outside `location/admin/` and is guarded by **`PartnerGuard`** (`src/common/guards/partner.guard.ts`), not `ClerkAuthGuard`. `PartnerGuard` only checks that the request carries an `x-partner-id` header with a non-empty string value — it does **not** look up or validate the partner ID against any database record (contrast with the public API's `AuthGuard`, which validates the bearer token is a real, enabled partner UUID). Any caller that sets `x-partner-id: anything` passes this guard. There is no `@Roles` concept here since it's not Clerk-authenticated at all.

**Summary:** Two flavors of the full state list, for populating state dropdowns/selectors — likely called by the EV Life frontend acting as a "partner" (per the `x-partner-id` convention used elsewhere in the codebase) rather than the Clerk-authenticated admin dashboard.

- `GET /v1/location/state` → `{ data: [{ id, name }, ...] }` (`LookupItem[]`, `src/incentive/interfaces/lookup-item.interface.ts`). Backed by `StateService.getStatesForDisplay()`, which uses a **1-hour in-process TTL cache** (`STATES_CACHE_TTL_MS`, module-local since `LocationModule` doesn't register `CacheModule`/`CACHE_MANAGER` the way other lookup services do) — so a state added to the DB may take up to an hour to appear here, and the cache is per-process (not shared across instances, and cleared on restart/deploy).
- `GET /v1/location/state/lookup` → `{ data: [{ id, name, code }, ...] }` (`StateLookup[]`, adds the 2-letter `code`), ordered `name asc`. **Not cached** — hits the DB on every call.

**Params:** none for either route.

**Example response** (`/lookup`):

```json
{ "data": [{ "id": 1, "name": "Alabama", "code": "AL" }, { "id": 2, "name": "Alaska", "code": "AK" }] }
```

**Notable errors:** None specific to these handlers — no input to validate; a DB outage would surface as the generic `500` Internal Server Error envelope.

**Notes:** This is a distinct `StateService` (`src/location/state/state.service.ts`) from the climate module's `StateService` (`src/climate/state/state.service.ts`) documented above — same class name, different module, different responsibility (pure state lookup here vs. state+rates there). Don't confuse the two when searching the codebase.
