# Admin API — Income Guideline, Sniffer-Differ, Summary & Metrics

This document covers the callable HTTP surface for three admin sub-areas under `src/incentive/admin/**`:

- **Income Guideline Admin** — CRUD for the poverty-level/income-guideline reference data used to gate income-qualified incentives.
- **Sniffer-Differ Admin** — CRUD and queueing controls for the "sniffer-differ" incentive-monitoring subsystem (per-incentive scrape configuration, failure tracking, and the work queue that feeds the monitor worker). This doc only covers the callable admin API shapes; the sniffer-differ concept itself (what it does, how the worker consumes the queue) is covered in a separate document.
- **Summary & Metrics Admin** — endpoints for managing incentive eligibility-criteria summaries and for reading partner API usage metrics.

All endpoints in this document live under the URI-versioned `/v1` prefix (see `00-overview-and-conventions.md`) and are part of the **Admin API surface** — protected by `ClerkAuthGuard` unless otherwise noted. None of them declare a `@Roles(...)` requirement, so per the guard's rules (see `00-overview-and-conventions.md` → Authentication → Clerk auth), **any authenticated Clerk user (or the admin override key) can call them** — there is no `admin`/`superAdmin` role gate on any route documented below. One route (`GET .../sniffer-differ/excluded`) has **no guard at all** — see its section for details.

**Global error-status caveat:** every controller in this document is decorated `@UseFilters(SentryFilter)`. That filter (see `00-overview-and-conventions.md` → Error handling) only special-cases two exception types for the HTTP status code it returns: `SchemaValidationError` (Zod validation failures from `@ValidatedBody`/`@ValidatedQuery`) → `400`, and everything else — including NestJS's `NotFoundException`, `ConflictException`, `AtlasError`, and any other thrown error — falls through to the filter's default and is returned as **`HTTP 500`**, even though the error envelope's `title`/`detail` clearly indicates a 404/409-style condition. Callers must inspect the JSON body, not just the status code, to distinguish "not found" from a genuine server error. This applies to every endpoint below unless explicitly noted otherwise.

---

## Income Guideline Admin

Income guidelines back the "considered impoverished" checks used by income-qualified incentives (see `IncomeGuidelineService.calculateProgramPovertyLevels`). There are three guideline *types* — `FEDERAL`, `FEDERAL_EXTENDED`, and `CUSTOM` — each with its own `customData` shape, each managed by its own sub-controller (`federal`, `extended-federal`, `custom`), plus a top-level read endpoint that returns all three types together. All mutating endpoints reset a shared one-hour cache (`IncomeGuidelines_CacheKey`) so subsequent reads (both this API and the incentives engine) see fresh data immediately.

Controller: `src/incentive/admin/income-guideline/income-guideline.controller.ts` (+ `custom/`, `extended-federal/`, `federal/` sub-controllers)
Service: `src/incentive/income-guideline/income-guideline.service.ts` (`IncomeGuidelineService`)

### GET /v1/incentive/admin/income-guideline

**Auth:** `ClerkAuthGuard` (any authenticated user). No `@Roles`.
**Summary:** Returns every income guideline, grouped by type (federal / federal-extended / custom).
**Path/query params:** none.
**Request body:** none.

**Example request:**
```
GET /v1/incentive/admin/income-guideline
Authorization: Bearer <clerk-session-token>
```

**Response shape:**
```json
{
  "data": {
    "federalGuidelines": [ { "id": 1, "incomeGuidelineType": "FEDERAL", "name": "...", "notes": "...", "customData": { "states": [ { "stateId": 1, "baseAmount": 14580, "increasePerPerson": 5140 } ] } } ],
    "federalGuidelinesExtended": [ { "id": 2, "incomeGuidelineType": "FEDERAL_EXTENDED", "name": "...", "customData": { "multiplier": 2, "federalIncomeGuidelineId": 1, "federalIncomeGuidelineName": "...", "urls": [ { "title": "...", "url": "...", "note": "..." } ] } } ],
    "customGuidelines": [ { "id": 3, "incomeGuidelineType": "CUSTOM", "name": "...", "customData": { "guidelines": [ { "householdSize": 1, "incomeLimit": 30000 } ] } } ]
  }
}
```

**Example response:** as above (success envelope, `data` populated).
**Notable errors:** none specific; falls through to the generic 500 path on unexpected errors.
**Notes:** Backed by a 1-hour in-memory/cache-manager cache (`IncomeGuidelines_CacheKey`); the cache is invalidated by every add/edit/delete call across all three sub-controllers, so writes are visible on the very next read.

---

### POST /v1/incentive/admin/income-guideline/federal

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Creates a new `FEDERAL`-type income guideline (a table of base amounts/increase-per-person by state).
**Path/query params:** none.

**Request body** (`addFederalGuidelineSchema`):
```json
{
  "name": "2024 Federal Poverty Guideline",
  "notes": "optional free text",
  "customData": {
    "states": [
      { "stateId": 1, "baseAmount": 14580, "increasePerPerson": 5140 }
    ]
  }
}
```
`name` is required (string). `customData.states` is a required array of `{ baseAmount: number, increasePerPerson: number, stateId: number }`.

**Example request:**
```
POST /v1/incentive/admin/income-guideline/federal
Authorization: Bearer <clerk-session-token>
Content-Type: application/json

{ "name": "2024 Federal Poverty Guideline", "customData": { "states": [ { "stateId": 1, "baseAmount": 14580, "increasePerPerson": 5140 } ] } }
```

**Response shape:** `{ "data": true }` — the controller discards the created row and returns a boolean.
**Notable errors:** `400` if the body fails Zod validation (missing `name`, non-numeric `customData` fields, etc.).
**Notes:** Resets the income-guideline cache on success.

---

### PUT /v1/incentive/admin/income-guideline/federal

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Edits an existing `FEDERAL` guideline in place (full replace of `name`/`notes`/`customData`).
**Path/query params:** none — the target row is identified by `id` inside the request body.

**Request body** (`editFederalGuidelineSchema` — same as add, plus required `id`):
```json
{ "id": 1, "name": "2024 Federal Poverty Guideline (revised)", "customData": { "states": [ { "stateId": 1, "baseAmount": 15000, "increasePerPerson": 5200 } ] } }
```

**Example response:** `{ "data": true }`
**Notable errors:** `400` on schema validation failure. A Prisma "record not found" error if `id` doesn't exist falls through the filter's generic branch → `500`, per the global caveat above.
**Notes:** There is **no `DELETE` route on the `federal` sub-controller** — federal guidelines can only be created/edited via this controller, not deleted through this endpoint group (the `custom` and `extended-federal` controllers both expose `DELETE :id`, calling the same shared `deleteIncomeGuideline`, but `federal` does not).

---

### POST /v1/incentive/admin/income-guideline/extended-federal

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Creates a `FEDERAL_EXTENDED` guideline — a multiplier applied on top of an existing federal guideline (e.g. "200% of federal poverty line"), referencing it by `federalIncomeGuidelineId`.

**Request body** (`addExtendedFederalGuidelineSchema`):
```json
{
  "name": "200% Federal Poverty Line",
  "notes": "optional",
  "customData": {
    "multiplier": 2,
    "federalIncomeGuidelineId": 1,
    "urls": [ { "title": "Program page", "url": "https://example.gov/program", "note": "optional" } ]
  }
}
```
`customData.multiplier` and `customData.federalIncomeGuidelineId` are required numbers. `customData.federalIncomeGuidelineName` is not accepted from the client — the service looks up and injects it server-side (see Notes).

**Example response:** `{ "data": true }`
**Notable errors:**
- `400` on schema validation failure.
- If `federalIncomeGuidelineId` does not reference an existing `FEDERAL`-type guideline, the service throws a plain `Error` ("Failed to create Extended Guideline: No Federal income guideline was found with id …"), which is **not** an `AtlasError`/`SchemaValidationError`, so it lands in the filter's generic branch → `500` with that message as `detail`.
**Notes:** `IncomeGuidelineService.validateAndSetParentFederalGuidelineName` resolves the parent federal guideline's `name` and stamps it onto `customData.federalIncomeGuidelineName` before saving, purely so the admin UI can display it without a join.

---

### PUT /v1/incentive/admin/income-guideline/extended-federal

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Edits an existing `FEDERAL_EXTENDED` guideline. Same parent-guideline validation/name-stamping as create.

**Request body** (`editExtendedFederalGuidelineSchema` — add schema + required `id`):
```json
{ "id": 2, "name": "200% Federal Poverty Line", "customData": { "multiplier": 2, "federalIncomeGuidelineId": 1, "urls": [] } }
```

**Example response:** `{ "data": true }`
**Notable errors:** same as the `POST` variant (schema `400`; missing parent guideline → generic `500`).

---

### DELETE /v1/incentive/admin/income-guideline/extended-federal/:id

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Deletes any income guideline by numeric id (despite living under `extended-federal`, this calls the same shared `deleteIncomeGuideline(id)` used by `custom`'s delete route — it is not type-restricted).
**Path params:** `id` — numeric guideline id, parsed with `parseInt` (no radix; non-numeric input becomes `NaN` and is passed straight to Prisma).

**Example request:**
```
DELETE /v1/incentive/admin/income-guideline/extended-federal/2
Authorization: Bearer <clerk-session-token>
```

**Response shape:** `{ "data": true }`
**Notable errors:** Deleting a non-existent id throws a Prisma "record to delete does not exist" error → uncaught by `AtlasError`/`SchemaValidationError` special-casing → generic `500`.
**Notes:** The handler is literally named `deleteExtendedFederalGuideline` but has no type restriction — it will delete a `FEDERAL` or `CUSTOM` row too if given that id. Same is true of the identically-shaped route on the `custom` controller.

---

### POST /v1/incentive/admin/income-guideline/custom

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Creates a `CUSTOM` guideline — an explicit `householdSize → incomeLimit` table (used for programs with an ad hoc income table rather than a federal-poverty-line formula).

**Request body** (`addCustomGuidelineSchema`):
```json
{
  "name": "SELCO Vehicle Rebate Income Table",
  "notes": "optional",
  "customData": { "guidelines": [ { "householdSize": 1, "incomeLimit": 30000 }, { "householdSize": 2, "incomeLimit": 40000 } ] }
}
```

**Example response:** `{ "data": true }`
**Notable errors:** `400` on schema validation failure.

---

### PUT /v1/incentive/admin/income-guideline/custom

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Edits an existing `CUSTOM` guideline.
**Request body** (`editCustomGuidelineSchema` — add schema + required `id`):
```json
{ "id": 3, "name": "SELCO Vehicle Rebate Income Table", "customData": { "guidelines": [ { "householdSize": 1, "incomeLimit": 31000 } ] } }
```
**Example response:** `{ "data": true }`
**Notable errors:** `400` on schema validation failure; missing `id` → Prisma error → generic `500`.

---

### DELETE /v1/incentive/admin/income-guideline/custom/:id

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Deletes any income guideline by id — identical shared implementation to the `extended-federal` delete route above.
**Path params:** `id` (numeric, `parseInt`-parsed).
**Example response:** `{ "data": true }`
**Notable errors:** non-existent id → Prisma error → generic `500`.

---

## Sniffer-Differ Admin

The sniffer-differ subsystem periodically re-scrapes incentive-program source pages and diffs the result against stored data, flagging drift for admin/AI review. This section documents the admin-facing CRUD/queue API only:

- **`configuration`** — per-incentive scrape settings (cookies, custom LLM instructions, export format, proxy toggle, last-run bookkeeping).
- **`excluded`** — read-only list of incentives opted out of sniffer-differ (`includeInSnifferDiffer: false`).
- **`failures`** — a log of scrape/processing failures per incentive, with resolve/unresolve workflow.
- **`last-run`** — a narrow upsert endpoint used to record the most recent scrape result, keyed by `incentiveId`.
- **`queue`** — pushes work items onto the shared cache-manager-backed queue (`ListName.SnifferDifferQueue`, i.e. Redis list key `sniffer-differ:queue`) that a separate worker consumes.

Controllers: `src/incentive/admin/sniffer-differ/{configuration,excluded,failures,last-run,queue}/*.controller.ts`
Services: `src/incentive/sniffer-differ/{configuration,excluded,failures,queue}/*.service.ts`

### POST /v1/incentive/admin/sniffer-differ/configuration

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Creates a sniffer-differ configuration row for one incentive.
**Request body** (`createSnifferDifferConfigurationSchema`):
```json
{
  "incentiveId": "b3f1c2a0-1234-4abc-9def-0123456789ab",
  "cookieKeyValues": [ { "key": "session", "value": "abc123" } ],
  "customInstructions": "optional free text",
  "customInstructionsAdmin": "optional",
  "customInstructionsDescription": "optional",
  "customInstructionsEligibilityCriteria": "optional",
  "customInstructionsFilingSteps": "optional",
  "enhancedProxy": false,
  "exportFormat": "MARKDOWN",
  "useOnlyMainContent": true
}
```
`incentiveId` is a required UUID. `exportFormat` defaults to `MARKDOWN` (enum `HTML | MARKDOWN`). `enhancedProxy` defaults `false`, `useOnlyMainContent` defaults `true`, `cookieKeyValues` defaults `[]`.

**Response shape:**
```json
{
  "data": {
    "id": "...", "incentiveId": "b3f1c2a0-...", "cookieKeyValues": [], "customInstructions": null,
    "customInstructionsAdmin": null, "customInstructionsDescription": null, "customInstructionsEligibilityCriteria": null,
    "customInstructionsFilingSteps": null, "enhancedProxy": false, "exportFormat": "MARKDOWN",
    "lastResultData": null, "lastResultTime": null, "createdAt": "2026-01-01T00:00:00.000Z", "updatedAt": "2026-01-01T00:00:00.000Z"
  }
}
```
**Notable errors:**
- `409 ConflictException` if a configuration already exists for `incentiveId` — thrown as a NestJS `ConflictException`, but per the global caveat this is still returned as HTTP `500` (title "Internal Server Error", `detail`: "Configuration already exists for incentive …").
- `404 NotFoundException` if `incentiveId` doesn't reference a real incentive — same caveat, returned as HTTP `500`.
- `400` on Zod schema validation failure (e.g. malformed UUID) — this one *does* get the correct `400` status.
**Notes:** One configuration per incentive (unique on `incentiveId`).

---

### GET /v1/incentive/admin/sniffer-differ/configuration/:incentiveId

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Fetches the sniffer-differ configuration for one incentive.
**Path params:** `incentiveId` — UUID string, taken as-is from the path (not Zod-validated at the param level).
**Example request:** `GET /v1/incentive/admin/sniffer-differ/configuration/b3f1c2a0-1234-4abc-9def-0123456789ab`
**Response shape:** same `SnifferDifferConfigurationResponseDto` object as the `POST` response above.
**Notable errors:** `404 NotFoundException` if no configuration exists for that incentive — returned as HTTP `500` per the global caveat.

---

### PUT /v1/incentive/admin/sniffer-differ/configuration/:incentiveId

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Updates an existing configuration's fields (cookies, instructions, export format, proxy toggle, `useOnlyMainContent`, and optionally `lastResultData`/`lastResultTime`).
**Path params:** `incentiveId`.
**Request body** (`updateSnifferDifferConfigurationSchema` — same base fields as create, minus `incentiveId`, plus optional `lastResultData`/`lastResultTime`):
```json
{ "exportFormat": "HTML", "enhancedProxy": true, "useOnlyMainContent": false }
```
**Response shape:** updated `SnifferDifferConfigurationResponseDto`.
**Notable errors:** `404 NotFoundException` if no configuration exists for `incentiveId` → HTTP `500` per the global caveat. `400` on schema validation failure.
**Notes:** Body is passed straight through to `prisma.snifferDifferConfiguration.update({ data: dto })` — any field omitted from the request is left untouched (Prisma partial update), not reset to a default.

---

### DELETE /v1/incentive/admin/sniffer-differ/configuration/:incentiveId

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Deletes the sniffer-differ configuration for one incentive.
**Path params:** `incentiveId`.
**Response shape:** `{ "data": true }`
**Notable errors:** `404 NotFoundException` if none exists → HTTP `500` per the global caveat.

---

### GET /v1/incentive/admin/sniffer-differ/excluded

**Auth:** **None.** This controller has no `@UseGuards(ClerkAuthGuard)` decorator and there is no global auth guard registered in `app.module.ts`/`main.ts` — the route is reachable by anyone who can hit the API, without a bearer token of any kind. This is inconsistent with every other route in this document and worth flagging if reviewed for security.
**Summary:** Lists incentives excluded from sniffer-differ monitoring (`includeInSnifferDiffer: false`, `isDeleted: false`), ordered by slug.
**Path/query params:** none.

**Example request:**
```
GET /v1/incentive/admin/sniffer-differ/excluded
```

**Response shape:**
```json
{ "data": [ { "id": "b3f1c2a0-...", "slug": "some-incentive-slug", "title": "Some Incentive Title" } ] }
```
**Notable errors:** none specific.
**Notes:** Read-only — there is no corresponding write endpoint in this controller; toggling `includeInSnifferDiffer` happens elsewhere in the incentive admin CRUD (outside the scope of this document).

---

### POST /v1/incentive/admin/sniffer-differ/failures

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Records a scrape/processing failure for an incentive. If an unresolved failure already exists for that incentive, it is updated in place (message/details/`createdAt` refreshed) rather than duplicated.
**Request body** (`createSnifferDifferFailureSchema`):
```json
{ "incentiveId": "b3f1c2a0-1234-4abc-9def-0123456789ab", "errorMessage": "Timed out fetching source page", "errorDetails": { "statusCode": 504 } }
```
`incentiveId` required UUID, `errorMessage` required non-empty string, `errorDetails` optional (any shape).

**Response shape:**
```json
{
  "data": {
    "id": "...", "incentiveId": "b3f1c2a0-...", "errorMessage": "Timed out fetching source page",
    "errorDetails": { "statusCode": 504 }, "isResolved": false, "createdAt": "2026-01-01T00:00:00.000Z",
    "resolvedAt": null, "incentive": { "id": "b3f1c2a0-...", "title": "Some Incentive", "slug": "some-incentive-slug" }
  }
}
```
**Notable errors:** `404 NotFoundException` if `incentiveId` doesn't exist → HTTP `500` per the global caveat. `400` on schema validation.
**Notes:** This is also called internally by the queue endpoints below whenever `addIncentiveMonitorToSnifferDifferQueue` fails for an incentive — failures aren't only created by direct API calls.

---

### GET /v1/incentive/admin/sniffer-differ/failures

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Paginated, filterable list of sniffer-differ failures.
**Query params** (`getFailuresQuerySchema`, all optional):
- `incentiveId` — UUID, filters to one incentive.
- `isResolved` — string `"true"`/`"false"` (compared as a string equality, not coerced to boolean by Zod — see Notes).
- `page` — coerced number, default `1`, min `1`.
- `limit` — coerced number, default `20`, min `1`, max `100`.

**Example request:** `GET /v1/incentive/admin/sniffer-differ/failures?isResolved=false&page=1&limit=20`

**Response shape:**
```json
{
  "data": {
    "failures": [ { "id": "...", "incentiveId": "...", "errorMessage": "...", "errorDetails": null, "isResolved": false, "createdAt": "...", "resolvedAt": null, "incentive": { "id": "...", "title": "...", "slug": "..." } } ],
    "total": 1, "page": 1, "limit": 20, "totalPages": 1
  }
}
```
**Notable errors:** none specific beyond the generic 500 path.
**Notes:** `isResolved` is matched with `isResolved === 'true'` in the service — passing anything other than the literal string `"true"` (including `"1"` or omitting query-string casing) is treated as `false`; there's no validation rejecting other values.

---

### GET /v1/incentive/admin/sniffer-differ/failures/unresolved

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Returns all unresolved failures (unpaginated), newest first.
**Response shape:** `{ "data": [ SnifferDifferFailureResponseDto, ... ] }` (same shape as one entry above, as a flat array — not the paginated envelope).
**Notes:** Declared before `GET :id` in the controller so the literal `unresolved` path segment is matched instead of being captured as an `:id` — route order matters here.

---

### GET /v1/incentive/admin/sniffer-differ/failures/:id

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Fetches one failure by id.
**Path params:** `id` — failure row id (string/UUID).
**Response shape:** single `SnifferDifferFailureResponseDto`, same shape as above.
**Notable errors:** `404 NotFoundException` if not found → HTTP `500` per the global caveat.

---

### PATCH /v1/incentive/admin/sniffer-differ/failures/:id/resolve

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Convenience shortcut that marks a failure resolved (equivalent to `PATCH :id` with `{ "isResolved": true }`).
**Path params:** `id`.
**Request body:** none.
**Response shape:** updated `SnifferDifferFailureResponseDto` (`isResolved: true`, `resolvedAt` set to now).
**Notable errors:** `404 NotFoundException` if not found → HTTP `500` per the global caveat.

---

### PATCH /v1/incentive/admin/sniffer-differ/failures/:id

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Updates a failure's resolved state directly.
**Path params:** `id`.
**Request body** (`updateSnifferDifferFailureSchema`):
```json
{ "isResolved": true }
```
`isResolved` is optional; if omitted, the update is effectively a no-op (empty `updateData`).
**Response shape:** updated `SnifferDifferFailureResponseDto`.
**Notable errors:** `404 NotFoundException` if not found → HTTP `500` per the global caveat.
**Notes:** Setting `isResolved: true` stamps `resolvedAt` with the current time only if it wasn't already set; setting `isResolved: false` clears `resolvedAt` back to `null`.

---

### DELETE /v1/incentive/admin/sniffer-differ/failures/:id

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Deletes a failure record permanently.
**Path params:** `id`.
**Response shape:** `{ "data": true }`
**Notable errors:** `404 NotFoundException` if not found → HTTP `500` per the global caveat.

---

### PATCH /v1/incentive/admin/sniffer-differ/last-run

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Records the result of the most recent sniffer-differ scrape for an incentive. This is an upsert keyed by `incentiveId` in the body (not the path) — if no configuration row exists yet, one is created; otherwise the existing row's `lastResultData`/`lastResultTime` are updated.
**Request body** (`updateSnifferDifferConfigurationForLastResultSchema`):
```json
{ "incentiveId": "b3f1c2a0-1234-4abc-9def-0123456789ab", "lastResultData": { "diffSummary": "no changes detected" } }
```
`incentiveId` required UUID; `lastResultData` optional arbitrary object.

**Response shape:** full `SnifferDifferConfigurationResponseDto` (same shape as the `configuration` controller's responses).
**Notable errors:** `400` on schema validation only; no not-found case since it upserts.
**Notes:** `lastResultTime` is always set server-side to `new Date()` on every call — it cannot be supplied by the client. This is the endpoint the sniffer-differ worker (or whatever process finishes a scrape) is expected to call back into after processing a queued item, distinct from the `configuration` controller's own `PUT`, which also accepts `lastResultData`/`lastResultTime` but is keyed by path param and requires an existing row.

---

### POST /v1/incentive/admin/sniffer-differ/queue

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Enqueues one or more specific incentives to be re-scraped/re-processed by the sniffer-differ worker. Builds a full snapshot payload of each incentive's current data (existing admin fields, filing steps, links flagged `enabledForSnifferDiffer`, current sniffer-differ configuration) and pushes it onto the `sniffer-differ:queue` list with `ListType.IncentiveMonitor`.
**Request body** (`addIncentiveMonitorMessageSchema`):
```json
{
  "incentiveIds": ["b3f1c2a0-1234-4abc-9def-0123456789ab"],
  "runAdminData": true,
  "runDescription": false,
  "runEligibilityCriteria": true,
  "runFilingStep": true,
  "publishDescription": false,
  "publishFilingStep": false
}
```
`incentiveIds` required, min 1 UUID. All `run*`/`publish*` flags are optional booleans with defaults (`runAdminData: true`, `runDescription: false`, `runEligibilityCriteria: true`, `runFilingStep: true`, `publishDescription: false`, `publishFilingStep: false`).

**Response shape:**
```json
{ "data": { "successfulIds": ["b3f1c2a0-..."], "failedIds": [], "missingIncentiveIds": [] } }
```
**Notable errors:** If any `incentiveIds` don't resolve to real incentives, the controller throws an `AtlasError` ("Incentive IDs not found: …") — this **is** one of the two exception types the filter special-cases, but note it still results in HTTP `500` (the filter never overrides the default 500 for `AtlasError`, only for `SchemaValidationError`). `400` on schema validation failure. Per-incentive failures during enqueue don't throw — they're recorded in `failedIds` and also written to the `failures` log (see `POST .../failures` above).
**Notes:** Synchronous — waits for all incentives to be processed (looked up, payload built, pushed to queue) before responding, unlike the `all-active*` routes below.

---

### POST /v1/incentive/admin/sniffer-differ/queue/all-active

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Fire-and-forget: queues every incentive with `includeInSnifferDiffer: true` for a full run. Marks all currently-unresolved failures as resolved first (treating this as a fresh run), and posts a Slack notification to the `snifferDiffer` channel.
**Request body** (`snifferDifferRunOptionOptionalBodySchema` — optional; `null`/omitted body is coerced to `{}` and defaults apply): same shape as the `run*`/`publish*` flags above, all optional.
**Response:** `HTTP 202 Accepted` immediately, `{ "data": { "message": "Accepted" } }` — the actual queueing (`addAllActiveIncentivesToQueue`) runs asynchronously after the response is sent (the controller calls the service without awaiting it, using `void`).
**Notable errors:** none surfaced to the caller — errors during the background run are only logged/Slacked, not returned in this response (since the response has already been sent).
**Notes:** Because this is fire-and-forget, a `202` response does **not** guarantee the run succeeded or even started cleanly; check `GET .../failures` or Slack for outcome.

---

### POST /v1/incentive/admin/sniffer-differ/queue/all-active-filing-steps

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Fire-and-forget: queues every active incentive with a fixed option set that only publishes filing steps (`runFilingStep: true, publishFilingStep: true`, all other run/publish flags `false`). Posts a Slack notification first.
**Request body:** none accepted (no `@ValidatedBody`).
**Response:** `HTTP 202 Accepted`, `{ "data": { "message": "Accepted" } }`.
**Notable errors:** none surfaced synchronously (same fire-and-forget caveat as `all-active`).

---

### POST /v1/incentive/admin/sniffer-differ/queue/all-active-description

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Fire-and-forget: queues every active incentive with a fixed option set that only generates+publishes descriptions (`runDescription: true, publishDescription: true`, all other flags `false`). Posts a Slack notification first.
**Request body:** none accepted.
**Response:** `HTTP 202 Accepted`, `{ "data": { "message": "Accepted" } }`.
**Notable errors:** none surfaced synchronously.

---

### POST /v1/incentive/admin/sniffer-differ/queue/retry-failures

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Synchronously re-queues every currently unresolved failure (`runAdminData/runDescription/runEligibilityCriteria/runFilingStep: true`, publish flags `false`, priority `High`), and marks each successfully re-queued failure resolved.
**Request body:** none.
**Response shape:**
```json
{ "data": { "message": "Retried 3 failed incentives", "totalRetried": 3, "successfulIds": [...], "failedIds": [...], "missingIncentiveIds": [...] } }
```
If there are no unresolved failures: `{ "data": { "message": "No unresolved failures found", "totalRetried": 0, "successfulIds": [], "failedIds": [], "missingIncentiveIds": [] } }`.
**Notable errors:** none specific; unlike `POST /queue`, this endpoint does not throw on missing incentives — `missingIncentiveIds` is just reported.

---

### POST /v1/incentive/admin/sniffer-differ/queue/retry-specific/:incentiveId

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Synchronously re-queues one specific incentive at `High` priority with all run flags enabled, and resolves any unresolved failures for it on success.
**Path params:** `incentiveId` — UUID.
**Request body:** none.
**Response shape:** `{ "data": { "message": "Processed incentive b3f1c2a0-...", "successfulIds": [...], "failedIds": [...], "missingIncentiveIds": [...] } }`
**Notable errors:** none thrown; a nonexistent incentive shows up in `missingIncentiveIds`/`failedIds` rather than producing an error response.

---

## Summary & Metrics Admin

This group covers two unrelated concerns bundled under `src/incentive/admin/summary/**` and `src/incentive/admin/metrics/**`:

- **`summary/eligibility-criteria`** — direct upsert of an incentive's human-readable eligibility-criteria summary text (and optional value range).
- **`summary/queue`** — queues incentives for *AI-generated* eligibility-criteria summarization, pushed onto the same shared `sniffer-differ:queue` list (with `ListType.SummarizeEligibilityCriteria`) that the sniffer-differ worker also consumes.
- **`metrics`** — read-only dashboard of partner API call volume, unrelated to sniffer-differ/eligibility criteria.

Controllers: `src/incentive/admin/summary/eligibility-criteria/eligibility-criteria.controller.ts`, `src/incentive/admin/summary/queue/queue.controller.ts`, `src/incentive/admin/metrics/metrics.controller.ts`
Services: `src/incentive/summary/eligibility-criteria/eligibility-criteria.service.ts`, `src/incentive/summary/queue/queue.service.ts`, `src/incentive/metrics/metrics.service.ts`

### POST /v1/incentive/admin/summary/eligibility-criteria/:incentiveId

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Upserts the `incentiveSummary` row for an incentive — the human-facing eligibility-criteria summary text plus an optional min/max value range. Despite the `POST` verb, this is an upsert keyed by `incentiveId` (create if absent, update if present).
**Path params:** `incentiveId` — UUID, taken as-is from the path (not itself Zod-validated).
**Request body** (`upsertEligibilityCriteriaSummarySchema`):
```json
{ "criteriaSummary": "Available to households earning under 200% of the federal poverty line.", "highestValue": 7500, "lowestValue": 1000 }
```
`criteriaSummary` required, min length 1. `highestValue`/`lowestValue` optional numbers.

**Response shape:** `{ "data": true }`
**Notable errors:** `400` on schema validation (missing/empty `criteriaSummary`). An invalid/nonexistent `incentiveId` will fail at the database level (foreign key constraint on `incentiveSummary.incentiveId`) — falls through to the generic branch → `500`.
**Notes:** This is the record consumed elsewhere as `incentive.incentiveSummary.criteriaSummary` (e.g. it's embedded into the sniffer-differ queue payload as `eligibilityCriteriaSummary`). It can be set directly via this endpoint, or generated via the `summary/queue` endpoints below (which presumably call an LLM and then write back through this same underlying upsert — that generation path is out of scope for this admin-surface doc).

---

### POST /v1/incentive/admin/summary/queue

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Fire-and-forget: queues a specific list of incentives for AI eligibility-criteria summarization. Processes up to 5 incentives concurrently (`maxConcurrency = 5`), building a payload (`amount`, `description`, `eligibilityCriteria` from `conditionGrouping`, `id`, `incentiveId`, `slug`) and pushing each onto `sniffer-differ:queue` with `ListType.SummarizeEligibilityCriteria`.
**Request body** (`summarizeEligibilityCriteriaMessageSchema`):
```json
{ "incentiveIds": ["b3f1c2a0-1234-4abc-9def-0123456789ab"] }
```
`incentiveIds` required, min 1 UUID.

**Response:** `HTTP 202 Accepted` immediately:
```json
{ "data": { "status": "accepted", "queuedCount": 1 } }
```
The actual queueing work happens asynchronously after the response is sent (`void this.queueService...catch(...)`); `queuedCount` reflects the number of ids *requested*, not the number actually successfully queued.
**Notable errors:** `400` on schema validation (empty/missing `incentiveIds`, non-UUID entries). Per-incentive failures (incentive not found, etc.) during the background run are only logged via `Logger.error`, not surfaced to the caller.
**Notes:** Same underlying queue as sniffer-differ (`ListName.SnifferDifferQueue`), differentiated only by `ListType.SummarizeEligibilityCriteria` — the downstream worker branches on that type.

---

### POST /v1/incentive/admin/summary/queue/all-active

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Fire-and-forget: queues every currently-active incentive (via `IncentivesService.getAllActiveIncentiveIds()`) for eligibility-criteria summarization.
**Request body:** none.
**Response:** `HTTP 202 Accepted`, `{ "data": { "status": "accepted" } }` — note this response has no `queuedCount` field (unlike the specific-ids route above), since the count isn't known synchronously.
**Notable errors:** none surfaced synchronously; background errors only logged.

---

### GET /v1/incentive/admin/metrics

**Auth:** `ClerkAuthGuard`. No `@Roles`.
**Summary:** Returns a partner API call-volume dashboard for four hardcoded partners (MBUSA, Nissan, Hyundai, Genesis), each broken down into last 7/30/90/365-day counts. Unrelated to sniffer-differ or eligibility-criteria summaries — this is the only endpoint in this doc reading `partner_api_calls` (populated by `PartnerApiTrackingInterceptor` on the public partner API, per `00-overview-and-conventions.md`).
**Path/query params:** none.

**Example request:**
```
GET /v1/incentive/admin/metrics
Authorization: Bearer <clerk-session-token>
```

**Response shape:**
```json
{
  "data": {
    "MBUSA": { "last7Days": 120, "last30Days": 540, "last90Days": 1600, "lastYear": 6200 },
    "Nissan": { "last7Days": 40, "last30Days": 210, "last90Days": 700, "lastYear": 3100 },
    "Hyundai": { "last7Days": 15, "last30Days": 80, "last90Days": 250, "lastYear": 900 },
    "Genesis": { "last7Days": 2, "last30Days": 9, "last90Days": 40, "lastYear": 180 }
  }
}
```
Partner keys always appear in the fixed order MBUSA → Nissan → Hyundai → Genesis, each with all four zero-filled if there's no data.
**Notable errors:** none specific.
**Notes:** Results are cached in-process for 5 minutes (`METRICS_CACHE_TTL_MS`) via a simple module-level `{ value, expiresAt }` cache on `MetricsService` — not the shared cache-manager/Redis used elsewhere, so this cache is per-instance and does not survive a restart or get shared across horizontally-scaled instances. Partner ids are hardcoded UUID constants in `metrics.service.ts` (`PARTNER_IDS`), not read from the `partner` table, so a new partner won't appear here until the code is updated.
