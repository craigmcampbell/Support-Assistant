# Admin Incentives Endpoints

This document covers the callable HTTP surface for managing `Incentive` records through the internal admin dashboard: deleting, drafting, publishing (in full or piecemeal), searching, exporting, and inspecting the audit trail. It does **not** re-explain the underlying draft/publish/change-log/sniffer-differ mechanics — see the conceptual doc covering that subsystem for the "why." This doc is the "what to call and what comes back."

All routes below live under controllers in `src/incentive/admin/incentives/**`, are mounted at `incentive/admin/incentives*` and, per the URI-versioning convention in [00-overview-and-conventions.md](00-overview-and-conventions.md), are reachable with a `/v1` prefix, e.g. `https://api-staging.evlifeservices.com/v1/incentive/admin/incentives/search`.

**Auth**: every controller in this doc is `@UseGuards(ClerkAuthGuard)` with **no `@Roles(...)` decorator** anywhere in `src/incentive/admin/incentives/**` (verified by grep). That means every endpoint here only requires *some* authenticated Clerk session (or the `ADMIN_OVERRIDE_KEY` bearer token) — there is no `admin`/`superAdmin`/`user` role gate on any of them. See [00-overview-and-conventions.md](00-overview-and-conventions.md) for the full three-way Clerk auth resolution (admin override key / Clerk session / role gate).

**Response envelope**: every handler wraps its return value via `ResponseService.successResponse<T>()`, so every success body below is implicitly `{ "data": <shown shape> }` unless noted otherwise. All controllers are `@UseFilters(SentryFilter)`.

**Important cross-cutting error-handling quirk**: `SentryFilter` (`src/common/filters/sentry.filter.ts`) is a catch-all (`@Catch()`) exception filter. It special-cases exactly two exception types — `AtlasError` and `SchemaValidationError` (the latter thrown by the Zod `@ValidatedBody` pipe on request-body validation failure, → **HTTP 400**). **Every other exception — including NestJS's own `NotFoundException`, `ConflictException`, `BadRequestException`, and plain `throw new Error(...)` used throughout the underlying services — falls into the filter's default branch, which always responds with HTTP 500** and `title: "Internal Server Error"`, regardless of the semantic status code the exception class would normally carry. The `detail` field is still `exception.message`, so the human-readable reason is preserved in the body even though the status code is not what you'd expect from the exception class name. This applies to nearly every "not found" / "wrong status" error documented below. The one exception is `ClerkAuthGuard` itself, which returns `false` on auth failure — Nest turns that into a plain `403 Forbidden` before the filter's default-500 branch is reached the same way (see [00-overview-and-conventions.md](00-overview-and-conventions.md)).

**Actor attribution**: every mutating draft/publish endpoint calls `ClerkService.buildClerkActor(req)` to resolve a `ClerkActorDto` (`{ actorType: 'USER' | 'SNIFFER_DIFFER', clerkUserId: string | null, actorDisplayName: string }`) from the request's Clerk session (`getAuth(req)`), used to attribute the resulting change-log entry. If there's no Clerk `userId` on the request (e.g. a call made purely with the admin override key), the actor falls back to `{ actorType: 'SNIFFER_DIFFER', clerkUserId: null, actorDisplayName: 'Sniffer Differ' }` — so admin-override-key calls are attributed to "Sniffer Differ" in the change log, not to a human.

**`ReviewStatus` values** (referenced throughout): `DRAFT_NEW`, `DRAFT_EDIT`, `PUBLISHED`, `REVIEW`, `DELETED`.

**`IncentiveChangeEventType` values**: `DRAFT_CREATED`, `DRAFT_UPDATED`, `DRAFT_CANCELLED`, `PUBLISHED`, `PUBLISHED_NEW`.

---

## 1. Delete incentive

`DELETE /v1/incentive/admin/incentives/:id`

Controller: `src/incentive/admin/incentives/incentives.controller.ts` (`IncentivesController`)
Service: `IncentivesService.softDeleteIncentive` (`src/incentive/incentive.service.ts`)

**Auth**: `ClerkAuthGuard`, no `@Roles`.

**Summary**: Deletes an incentive. Soft-deletes published/in-review incentives; hard-deletes incentives that only ever existed as an unpublished draft.

**Path params**:
| Name | Type | Required | Description |
|---|---|---|---|
| `id` | string (UUID) | yes | Incentive id |

**Request body**: none.

**Example request**:
```
DELETE /v1/incentive/admin/incentives/3f1b1e0a-9e2e-4c9a-9f2f-2f2a1c9b1234
Authorization: Bearer <clerk-session-token-or-admin-override-key>
```

**Response** (`200`):
```json
{ "data": true }
```

**Notable errors**:
- Incentive not found → service `throw new Error(...)` → per the cross-cutting note above, this surfaces as **HTTP 500** with `detail: "Incentive with id <id> not found"`, not 404.
- No Zod body validation on this route (no body).

**Notes**:
- If `incentive.reviewStatus === 'DRAFT_NEW'` (i.e. the incentive was created as a draft and never published), the service calls `hardDeleteIncentive` (`src/incentive/incentive-hard-delete.util.ts`), which runs a transaction that cascades through `snifferDifferFailure`, `snifferDifferConfiguration`, `nonStackableIncentiveGroupMember`/`Group`, the eligibility condition-grouping tree, `incentiveFilingStep`, `incentiveSummary`, `incentiveLink`, clears `parentIncentiveId` on any children, then hard-`delete`s the `Incentive` row itself. In this branch the handler still returns `{ data: true }` even though the underlying service method returns `undefined`.
- For any other review status, this is a **soft** delete: sets `isDeleted: true`, `updatedAt: now`, and calls `IncentiveCacheService.removeIncentive(id, stateId)` to evict it from the Redis-backed incentive-finder cache. No change-log entry is written for a delete (unlike draft/publish operations).

---

## 2. Get incentive with draft data

`GET /v1/incentive/admin/incentives/draft/:id`

Controller: `src/incentive/admin/incentives/draft/draft.controller.ts` (`IncentivesDraftController`)
Service: `IncentiveDraftService.getIncentiveWithDraftData` (`src/incentive/incentive-draft/incentive-draft.service.ts`)

**Auth**: `ClerkAuthGuard`, no `@Roles`.

**Summary**: Returns the full editable incentive shape for the draft/edit UI — the persisted (published) fields merged with any in-flight `draftIncentiveData` JSON blob overlay.

**Path params**: `id` (string, UUID) — required.

**Request body**: none.

**Response** (`200`) — `GetIncentiveWithDraftDataResponse`:
```json
{
  "data": {
    "id": "3f1b1e0a-9e2e-4c9a-9f2f-2f2a1c9b1234",
    "isDraft": true,
    "isDeleted": false,
    "isPublished": true,
    "administratorAddress": null,
    "administratorEmail": null,
    "administratorImageName": null,
    "administratorIsFilingAddress": false,
    "administratorName": null,
    "administratorPhone": null,
    "administratorURL": null,
    "childIncentiveIds": [],
    "deadlineInDays": null,
    "deadlineStartsFrom": null,
    "description": "Rebate description text",
    "effectiveOn": null,
    "effectiveUntil": null,
    "amount": 2000,
    "amountDetail": "",
    "eligibilityCriteria": { "conditionGrouping": { "operator": "AND", "conditions": [] } },
    "expirationDate": null,
    "incentiveCategoryId": 1,
    "incentiveProductClassId": 1,
    "incentiveSourceId": 2,
    "incentiveTypeId": 3,
    "isWaitlisted": false,
    "links": [{ "id": 12, "link": "https://example.gov/rebate", "title": "Program page", "sortOrder": 0, "enabledForSnifferDiffer": true }],
    "filingSteps": [{ "id": 4, "title": "Apply online", "description": "Fill out the form", "sortOrder": 0 }],
    "nonStackableIncentiveIds": [],
    "slug": "example-state-rebate",
    "stateId": 5,
    "timeToReceive": null,
    "title": "Example State Rebate",
    "upto": true
  }
}
```

**Notable errors**: incentive not found → service `throw new Error(...)` → HTTP 500 (per cross-cutting note), `detail: "Incentive with id <id> not found"`.

**Notes**:
- `isDraft` is derived (`true` when `reviewStatus` is `DRAFT_NEW` or `DRAFT_EDIT`).
- Fields are computed by first building the "persisted" view via `transformToResponseFormat` (using DB columns/relations: `links`, `incentiveFilingSteps`, `childIncentives`, `nonStackableGroup`, plus a freshly computed `eligibilityCriteria` tree from `IncentiveConditionGroupingService`), then **shallow-spreading** the raw `draftIncentiveData` JSON blob (if any) on top — so any field present in the draft blob wins over the persisted value, and fields absent from the draft blob fall back to the persisted value.

---

## 3. Get draft changes (pending diff preview)

`GET /v1/incentive/admin/incentives/draft/:id/changes`

Controller: same file as #2 (`IncentivesDraftController`)
Service: `IncentiveDraftDiffService.getDraftChanges` (`src/incentive/incentive-draft-diff/incentive-draft-diff.service.ts`)

**Auth**: `ClerkAuthGuard`, no `@Roles`.

**Summary**: Computes a human-readable field-by-field diff between the currently persisted (published) incentive and its pending `draftIncentiveData`, for a review-before-publish UI.

**Path params**: `id` (string, UUID) — required.

**Response** (`200`) — `DraftChangesResponse`:
```json
{
  "data": {
    "incentiveId": "3f1b1e0a-9e2e-4c9a-9f2f-2f2a1c9b1234",
    "reviewStatus": "DRAFT_EDIT",
    "draftChanges": [
      { "property": "amount", "currentValue": "$2,000", "newValue": "$2,500" },
      { "property": "title", "currentValue": "Example State Rebate", "newValue": "Example State Rebate (2026)" }
    ]
  }
}
```

**Notable errors**: none specific to this route beyond generic 500s if the underlying incentive lookup fails.

**Notes**:
- `draftChanges[].property` names correspond to `GetIncentiveWithDraftDataResponse` field names; values are pre-formatted for display (lookups resolved to display names, dates/currency formatted, arrays of incentive ids resolved to slugs, etc.) via the diff service's field formatters — they are strings intended for direct rendering, not raw values.
- This is a read-only preview; it does not persist anything and is safe to poll repeatedly.

---

## 4. Create a new draft incentive

`POST /v1/incentive/admin/incentives/draft`

Controller: same file as #2 (`IncentivesDraftController`)
Service: `IncentiveDraftService.createDraftWithNewIncentive`

**Auth**: `ClerkAuthGuard`, no `@Roles`.

**Summary**: Creates a brand-new `Incentive` row in `DRAFT_NEW` review status (unpublished), from a full incentive-editor payload. This is the "start a new incentive" action in the admin UI.

**Request body** — validated against `draftIncentivePayloadSchema` (all draft fields are optional-with-defaults except the boolean/id fields, since drafts can be incomplete):

| Field | Type | Required | Notes |
|---|---|---|---|
| `administratorAddress` | string \| null | no | |
| `administratorEmail` | string \| null | no | |
| `administratorImageName` | string \| null | no | |
| `administratorIsFilingAddress` | boolean | yes | |
| `administratorName` | string \| null | no | |
| `administratorPhone` | string \| null | no | |
| `administratorURL` | string \| null | no | |
| `childIncentiveIds` | string[] | no | defaults `[]` |
| `deadlineInDays` | number \| null | no | |
| `deadlineStartsFrom` | string \| null | no | |
| `description` | string \| null | no | |
| `effectiveOn` | date \| null | no | accepts ISO string, empty string coerced to `null` |
| `effectiveUntil` | date \| null | no | same coercion |
| `amountDetail` | string \| null | no | defaults `''` |
| `incentiveCategoryId` | number | yes | |
| `incentiveProductClassId` | number | yes | |
| `incentiveSourceId` | number | yes | |
| `incentiveTypeId` | number | yes | |
| `isPublished` | boolean | yes | |
| `isWaitlisted` | boolean | yes | |
| `links` | array of `{ id?, link, title, sortOrder?, enabledForSnifferDiffer? (default true) }` | yes | |
| `filingSteps` | array of `{ id?, title? (default ''), description? (default ''), sortOrder }` | yes | |
| `nonStackableIncentiveIds` | string[] | no | defaults `[]` |
| `stateId` | number | yes | |
| `timeToReceive` | string \| null | no | |
| `upto` | boolean | yes | |
| `amount` | number | no | defaults `0` |
| `eligibilityCriteria` | `{ conditionGrouping?: {...} }` \| null | no | loosely-typed nested condition tree (relaxed schema vs. publish) |
| `expirationDate` | date \| null | no | |
| `slug` | string | no | defaults `''` |
| `title` | string | no | defaults `''` |

**Example request**:
```json
POST /v1/incentive/admin/incentives/draft
{
  "administratorIsFilingAddress": false,
  "incentiveCategoryId": 1,
  "incentiveProductClassId": 1,
  "incentiveSourceId": 2,
  "incentiveTypeId": 3,
  "isPublished": false,
  "isWaitlisted": false,
  "links": [],
  "filingSteps": [],
  "stateId": 5,
  "upto": false,
  "title": "New Draft Incentive",
  "slug": "new-draft-incentive"
}
```

**Response** (`200`): the raw Prisma `Incentive` row as created (not the full `GetIncentiveWithDraftDataResponse` shape — no `links`/`filingSteps` relations are re-fetched/included in the response for this endpoint):
```json
{
  "data": {
    "id": "9c1e2f3a-...",
    "slug": "new-draft-incentive",
    "title": "New Draft Incentive",
    "reviewStatus": "DRAFT_NEW",
    "isPublished": false,
    "draftIncentiveData": { "...": "the full submitted payload, stored verbatim as JSON" },
    "stateId": 5,
    "createdAt": "2026-08-08T00:00:00.000Z",
    "updatedAt": "2026-08-08T00:00:00.000Z"
  }
}
```

**Notable errors**: malformed body → `SchemaValidationError` → **HTTP 400** with field-path messages (this is the one route class where 4xx is actually returned as such, since it's raised by the Zod pipe before it reaches the handler).

**Notes**:
- The entire submitted payload is stored verbatim in the `draftIncentiveData` JSON column (`toJsonValue(dto)`); relation fields (`links`, `childIncentiveIds`, `nonStackableIncentiveIds`, `eligibilityCriteria`, `filingSteps`) are stripped out of the row's scalar columns before the Prisma `create` — they only live in the JSON blob until publish.
- A default `SnifferDifferConfiguration` row is created for the new incentive (`exportFormat: MARKDOWN`, `useOnlyMainContent: true`, empty cookies/instructions).
- Writes a `DRAFT_CREATED` change-log entry attributed to the resolved actor, with `currentValue: "Not specified"` for every non-empty field in the payload (this is the "creation" diff mode).

---

## 5. Update / replace draft for an existing incentive

`PUT /v1/incentive/admin/incentives/draft`

Controller: same file as #2 (`IncentivesDraftController`)
Service: `IncentiveDraftService.createOrReplaceDraftForIncentive`

**Auth**: `ClerkAuthGuard`, no `@Roles`.

**Summary**: Saves editor changes as a pending draft against an **existing** incentive (published or already-drafted). Does not publish — see the `publish` endpoints for that.

**Request body**: same shape as #4 (`draftExistingIncentiveSchema` = `draftIncentivePayloadSchema` + required `id: string (uuid)`).

**Example request**: same as #4's body plus `"id": "3f1b1e0a-9e2e-4c9a-9f2f-2f2a1c9b1234"`.

**Response** (`200`): the updated Prisma `Incentive` row (shape depends on branch — see Notes).

**Notable errors**: incentive not found → service `throw new Error(...)` → HTTP 500. Malformed body → `SchemaValidationError` → HTTP 400.

**Notes**:
- Behavior branches on the incentive's current `reviewStatus`:
  - `DRAFT_NEW` (still being authored, never published): the update **replaces** the row's scalar columns directly from `rest` of the DTO and fully replaces `links` (`deleteMany` + re-`create`), plus overwrites `draftIncentiveData`. Stays in `DRAFT_NEW`.
  - `PUBLISHED` (first edit since going live) or `DRAFT_EDIT` (already has a pending draft): only `draftIncentiveData` and `updatedAt` are written; `reviewStatus` is forced to `DRAFT_EDIT`. The published row's own columns/relations are left untouched until publish.
- Change-log event type is `DRAFT_CREATED` if this is the first edit off of `PUBLISHED`, otherwise `DRAFT_UPDATED`.
- **Short-circuit**: if this is *not* the first edit (`DRAFT_EDIT` → `DRAFT_EDIT`) and the diff against the previous draft payload computes zero changes, the update still happens but **no change-log entry is written**.

---

## 6. Cancel a draft

`PATCH /v1/incentive/admin/incentives/draft-cancel/:id`

Controller: `src/incentive/admin/incentives/draft-cancel/draft-cancel.controller.ts` (`IncentivesDraftCancelController`)
Service: `IncentiveDraftService.cancelDraft`

**Auth**: `ClerkAuthGuard`, no `@Roles`.

**Summary**: Discards a pending draft, reverting the incentive to its last-published state (or deleting it outright if it was never published).

**Path params**: `id` (string, UUID) — required.

**Request body**: none.

**Response** (`200`):
```json
{ "data": true }
```

**Notable errors**: incentive not found → `throw new Error(...)` → HTTP 500.

**Notes**:
- If `reviewStatus === 'DRAFT_NEW'`, hard-deletes the incentive (same `hardDeleteIncentive` cascade as the delete endpoint) — cancelling a never-published draft removes it entirely.
- Otherwise, resets `reviewStatus` to `PUBLISHED`, clears `draftIncentiveData` to SQL `NULL`, and resets `sendRedisMessageOnPublish` back to `true` (undoing any restricted-draft override — see endpoint #7).
- Always writes a `DRAFT_CANCELLED` change-log entry (with `changes: null`) in the non-hard-delete branch; the hard-delete branch writes **no** change-log entry (the row is gone).
- The response body is always `{ "data": true }` regardless of which branch ran, even though the service method itself returns `undefined`.

---

## 7. Update draft (restricted / sniffer-differ-safe fields only)

`PUT /v1/incentive/admin/incentives/draft-restricted`

Controller: `src/incentive/admin/incentives/draft-restricted/draft-restricted.controller.ts` (`IncentivesDraftRestrictedController`)
Service: `IncentiveDraftRestrictedService.createOrReplaceDraftForIncentiveRestricted` (`src/incentive/incentive-draft-restricted/incentive-draft-restricted.service.ts`)

**Auth**: `ClerkAuthGuard`, no `@Roles`.

**Summary**: A locked-down variant of the draft-update endpoint (#5) intended for lower-trust/automated callers (e.g. the sniffer-differ change-review flow). Business-critical fields (amount, eligibility criteria, title, slug, category/class/source ids, links, non-stackable ids, state) are always **re-sourced from the currently persisted DB row**, ignoring whatever the caller sent for them — only a narrow set of fields can actually be changed through this route.

**Request body** — `draftRestrictedExistingIncentiveSchema`: `draftExistingIncentiveSchema` with `amount`, `amountDetail`, `childIncentiveIds`, `eligibilityCriteria`, `incentiveCategoryId`, `incentiveProductClassId`, `incentiveSourceId`, `links`, `nonStackableIncentiveIds`, `slug`, `stateId`, `title`, `upto` **omitted**, plus:

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | string (uuid) | yes | |
| `administratorIsFilingAddress` | boolean | no | defaults `false` |
| `incentiveCategory` | string | yes, non-empty | **name**, not id — resolved server-side |
| `incentiveProductClass` | string | yes, non-empty | **name**, not id — resolved server-side |
| `incentiveSource` | string | yes, non-empty | **name**, not id — resolved server-side |
| `sendRedisMessageOnPublish` | boolean | no | writes directly to a DB column; controls whether the *next* publish fires the Redis summary/description enqueue |
| `description`, `filingSteps`, `deadlineInDays`, `deadlineStartsFrom`, `effectiveOn`, `effectiveUntil`, `expirationDate`, `timeToReceive`, `administratorAddress/Email/ImageName/Name/Phone/URL` | (as in base schema) | no | these are the fields actually settable through this endpoint |

**Example request**:
```json
PUT /v1/incentive/admin/incentives/draft-restricted
{
  "id": "3f1b1e0a-9e2e-4c9a-9f2f-2f2a1c9b1234",
  "administratorIsFilingAddress": false,
  "incentiveCategory": "Prepurchase",
  "incentiveProductClass": "Vehicle",
  "incentiveSource": "State",
  "description": "Updated description text",
  "filingSteps": [{ "title": "Apply online", "description": "Fill out the form", "sortOrder": 0 }]
}
```

**Response** (`200`): updated Prisma `Incentive` row (same branching as #5).

**Notable errors**:
- `incentiveCategory`/`incentiveProductClass`/`incentiveSource` name doesn't match any lookup row → `BadRequestException` is thrown (→ HTTP 500 per the cross-cutting filter note, `detail` names exactly which lookup(s) failed to resolve, e.g. `` `Draft-restricted update failed for incentive <id>: no lookup match for incentiveSource "Bogus"` ``). This also fires a best-effort Slack alert to the `snifferDiffer` channel (failure is swallowed, never blocks the response).
- Incentive not found → `throw new Error(...)` → HTTP 500.

**Notes**:
- `filingSteps`: only replaced if the caller sends a non-empty array; an empty/omitted `filingSteps` falls back to the persisted filing steps (this is the one "restricted" field that has fallback-to-existing semantics rather than pure lock).
- `description`: only overridden if explicitly present in the request body (`!== undefined`); omitting it keeps the persisted value.
- Same `DRAFT_NEW` vs `PUBLISHED`/`DRAFT_EDIT` branching, event-type selection, and zero-diff short-circuit as endpoint #5.

---

## 8. Publish an existing draft

`PUT /v1/incentive/admin/incentives/publish/:id`

Controller: `src/incentive/admin/incentives/publish/publish.controller.ts` (`PublishController`)
Service: `IncentivePublishService.publishDraft` (`src/incentive/incentive-publish/incentive-publish.service.ts`)

**Auth**: `ClerkAuthGuard`, no `@Roles`.

**Summary**: Publishes the incentive's **already-saved** `draftIncentiveData` blob (previously written via one of the draft endpoints above) — promoting it to live, persisted columns/relations and clearing the draft blob.

**Path params**: `id` (string, UUID) — required.

**Request body**: none (the draft data was already persisted by a prior draft call).

**Response** (`200`): the published Prisma `Incentive` row.

**Notable errors**:
- Incentive not found, or has no `draftIncentiveData` to publish, or is not currently `DRAFT_NEW`/`DRAFT_EDIT` (e.g. already `PUBLISHED`) → `throw new Error(...)` → HTTP 500 with a descriptive `detail` (`"No draft data found for this incentive"` / `"Cannot publish incentive with status: <status>"` / not-found message).

**Notes**:
- Runs inside a Prisma interactive transaction with an extended 15s timeout (`maxWait: 5s`) — publish rewrites the eligibility-condition-grouping tree and related subtables, which can be large.
- **Per-subtable equality gating**: before writing, the service diffs the draft payload's `links`, `filingSteps`, `childIncentiveIds`, `nonStackableIncentiveIds`, and `eligibilityCriteria` against what's currently persisted, and only runs `deleteMany`+`createMany` for subtables that actually changed (skipped entirely when promoting from `DRAFT_NEW`, where everything is treated as changed).
- Always resets `sendRedisMessageOnPublish` back to `true` inside the transaction, but **reads and returns the pre-transaction value** as `sendRedisMessages` to decide whether to fire the async jobs below — i.e. this call respects whatever was set via the restricted-draft endpoint (#7) for *this* publish, then re-arms the flag for next time.
- If `sendRedisMessages` was `true`: fires two **fire-and-forget** background jobs after responding (failures are logged, never surfaced to the caller): (1) `QueueService.addEligibilityCriteriaSummaryToQueue([id])` to refresh the eligibility-summary cache, and (2) `SnifferDifferQueueService.addIncentiveMonitorToSnifferDifferQueue([id], Normal, { runDescription: true, ... })` to kick off an async description regeneration.
- Always refreshes the Redis incentive-finder cache (`IncentiveCacheService.refreshCacheAfterPublish`) synchronously before responding, regardless of `sendRedisMessages` — that flag only gates the two background queue jobs above, not the cache write.
- The change-log diff computation and `PUBLISHED`/`PUBLISHED_NEW` change-log write happen **after** the HTTP response is sent (fire-and-forget); a slow/failed change-log write never delays or fails the publish response.

---

## 9. Publish new-or-existing incentive from an inline payload

`POST /v1/incentive/admin/incentives/publish`

Controller: same file as #8 (`PublishController`)
Service: `IncentivePublishService.publishFromDraftData`

**Auth**: `ClerkAuthGuard`, no `@Roles`.

**Summary**: Publishes directly from a full incentive payload passed in the request body — no prior draft-save call required. Handles both "publish a brand-new incentive" (no `id`) and "publish over an existing incentive" (`id` present) in one endpoint.

**Request body** — `publishIncentivePostBodySchema` = `z.union([publishExistingIncentiveSchema, publishNewIncentivePostBodySchema])` (existing-incentive branch checked first since it requires `id`). Same field set as the draft schema (#4) but **strict** (`.strict()` — unknown keys rejected) and with full-publish validation:

| Field | Type | Required | Notes vs. draft schema |
|---|---|---|---|
| `id` | string (uuid) | only for existing-incentive publish | omit entirely for new-incentive publish (must not send `id: undefined` either — strict schema) |
| `amount` | number | **yes** | not optional/defaulted like the draft schema |
| `slug` | string, non-empty | **yes** | |
| `title` | string, non-empty | **yes** | |
| `filingSteps` | array of `{ title (non-empty), description (non-empty), sortOrder }` | **yes**, entries fully required | draft schema allows empty `title`/`description` |
| `eligibilityCriteria` | `{ conditionGrouping?: {...} }` | no | each condition requires non-empty `source`, `valueType`, `outcome`, `operator`, `sourceField`, non-empty `value` (string or non-empty string array); `outcomeValue` required when `outcome` is `INCENTIVE_AMOUNT_INCREASE`/`INCENTIVE_AMOUNT_DECREASE`; each grouping with any conditions/sub-groupings must declare `operator: "AND" \| "OR"` |
| all other fields | same as draft schema (#4) | as listed there | |

**Example request (new incentive)**:
```json
POST /v1/incentive/admin/incentives/publish
{
  "administratorIsFilingAddress": false,
  "amount": 2000,
  "incentiveCategoryId": 1,
  "incentiveProductClassId": 1,
  "incentiveSourceId": 2,
  "incentiveTypeId": 3,
  "isPublished": true,
  "isWaitlisted": false,
  "links": [{ "link": "https://example.gov/rebate", "title": "Program page" }],
  "filingSteps": [{ "title": "Apply online", "description": "Fill out the form", "sortOrder": 0 }],
  "stateId": 5,
  "slug": "example-state-rebate",
  "title": "Example State Rebate",
  "upto": true
}
```

**Response** (`200`): the published Prisma `Incentive` row.

**Notable errors**: Zod validation failure (missing required field, unknown key, invalid condition tree) → `SchemaValidationError` → **HTTP 400** with a field-path message.

**Notes**:
- New-incentive branch (`createAndPublishNewIncentive`): creates the `Incentive` row directly with `reviewStatus: PUBLISHED` (skips the draft stage entirely) and treats every subtable as new (full `createMany` for links/filing steps/eligibility, no prior state to diff against).
- Existing-incentive branch: same per-subtable-equality gating, transaction, `sendRedisMessageOnPublish` read/reset, cache refresh, and fire-and-forget change-log behavior as endpoint #8 (`publishDraft`) — this shares almost all of its plumbing, just sourcing the publish payload from the request body instead of the persisted `draftIncentiveData`.
- New incentives **always** trigger the summary/description Redis queue jobs (`sendRedisMessages` is hardcoded `true` for the new-incentive path); only the existing-incentive path respects the `sendRedisMessageOnPublish` DB flag.

---

## 10. Publish description only

`PUT /v1/incentive/admin/incentives/publish-description/:id`

Controller: `src/incentive/admin/incentives/publish-description/publish-description.controller.ts` (`PublishDescriptionController`)
Service: `IncentivePublishDescriptionService.publishDescription` (`src/incentive/incentive-publish-description/incentive-publish-description.service.ts`)

**Auth**: `ClerkAuthGuard`, no `@Roles`.

**Summary**: Overwrites just the `description` field on an **already-published** incentive, bypassing the full draft/publish flow. Used by the async description-regeneration job (fired from endpoints #8/#9) and/or manual description edits.

**Path params**: `id` (string, UUID) — required.

**Request body** — `publishDescriptionSchema`:
| Field | Type | Required |
|---|---|---|
| `description` | string | yes |

**Example request**:
```json
PUT /v1/incentive/admin/incentives/publish-description/3f1b1e0a-9e2e-4c9a-9f2f-2f2a1c9b1234
{ "description": "Updated eligibility description..." }
```

**Response** (`200`): the updated Prisma `Incentive` row.

**Notable errors**:
- Incentive not found → `NotFoundException` → per the cross-cutting filter note, this returns **HTTP 500**, not 404.
- Incentive's `reviewStatus !== PUBLISHED` → `ConflictException` (semantically 409) → also surfaces as **HTTP 500** per the same filter behavior. Notably, **a change-log entry is still written before the exception is thrown** in this failure case — a `PUBLISHED`-type change-log row is logged with `currentValue` set to the actual review status and `newValue` explaining the publish failure, purely for audit-trail visibility of the rejected attempt, before the request fails.
- Malformed body (missing/wrong-typed `description`) → `SchemaValidationError` → HTTP 400.

**Notes**:
- Only fires a change-log entry (`PUBLISHED` event type, `property: "description"`) if the new description actually differs from the previous one (byte-for-byte string comparison, with `null`/`undefined` treated as `''`).

---

## 11. Publish filing steps only

`PUT /v1/incentive/admin/incentives/publish-filing-steps/:id`

Controller: `src/incentive/admin/incentives/publish-filing-steps/publish-filing-steps.controller.ts` (`PublishFilingStepsController`)
Service: `IncentivePublishFilingStepsService.publishFilingSteps` (`src/incentive/incentive-publish-filing-steps/incentive-publish-filing-steps.service.ts`)

**Auth**: `ClerkAuthGuard`, no `@Roles`.

**Summary**: Fully replaces the filing-step list on an **already-published** incentive, bypassing the full draft/publish flow.

**Path params**: `id` (string, UUID) — required.

**Request body** — `publishFilingStepsSchema`:
| Field | Type | Required |
|---|---|---|
| `filingSteps` | array, min 1, of `{ id? (number), title (non-empty, trimmed), description (non-empty, trimmed), sortOrder (number) }` | yes |

**Example request**:
```json
PUT /v1/incentive/admin/incentives/publish-filing-steps/3f1b1e0a-9e2e-4c9a-9f2f-2f2a1c9b1234
{
  "filingSteps": [
    { "title": "Apply online", "description": "Fill out the state form", "sortOrder": 0 },
    { "title": "Submit proof of purchase", "description": "Upload your purchase receipt", "sortOrder": 1 }
  ]
}
```

**Response** (`200`): the incentive row re-fetched with its (freshly inserted) `incentiveFilingSteps` relation included — includes DB-assigned `id`s for each step.

**Notable errors**: same as #10 — incentive not found (`NotFoundException`) or not `PUBLISHED` (`ConflictException`, with a pre-failure audit-log write) both surface as **HTTP 500** via the cross-cutting filter behavior. Malformed body → `SchemaValidationError` → HTTP 400 (requires at least one filing step; empty array is rejected by the schema's `.min(1)`).

**Notes**:
- Runs a `deleteMany` + `createMany` inside a transaction — full replace, not a merge/patch.
- Change-log entry (`PUBLISHED` event, `property: "filingSteps"`) is only written if the normalized (trimmed title/description + sortOrder) content actually differs from what was previously persisted; the log values are pre-formatted multi-line text via `formatFilingStepsForChangeLog`, not raw JSON.

---

## 12. Get incentive by slug

`GET /v1/incentive/admin/incentives/get-by-slug/:slug`

Controller: `src/incentive/admin/incentives/get-by-slug/get-by-slug.controller.ts` (`GetBySlugController`)
Service: `IncentivesService.getIncentiveBySlug` (`src/incentive/incentive.service.ts`)

**Auth**: `ClerkAuthGuard`, no `@Roles`.

**Summary**: Looks up a single incentive by its URL slug, with the full set of relations (category, type, source, product class, links, filing steps, summary, sniffer-differ config, child incentives, non-stackable group) plus its computed eligibility condition-grouping tree.

**Path params**: `slug` (string) — required.

**Response** (`200`): the raw Prisma `Incentive` row (with all listed relations included) plus a `conditionGrouping` field appended, or **`null` in `data` if no incentive matches the slug** (this route does not throw/404 on a miss — it returns a success envelope wrapping `null`).
```json
{ "data": { "id": "...", "slug": "example-state-rebate", "...": "full incentive + relations", "conditionGrouping": { "operator": "AND", "conditions": [] } } }
```
or, when not found:
```json
{ "data": null }
```

**Notable errors**: none — a miss is a `200` with `data: null`, not an error.

**Notes**: typed as `any` in the controller signature (`successResponse<any>`), so no compile-time contract is enforced on the response shape beyond what `IncentivesService.getIncentiveBySlug` actually returns.

---

## 13. Export all incentives

`GET /v1/incentive/admin/incentives/export`

Controller: `src/incentive/admin/incentives/export/export.controller.ts` (`ExportController`)
Service: `IncentivesService.getForExport` (`src/incentive/incentive.service.ts`)

**Auth**: `ClerkAuthGuard`, no `@Roles`.

**Summary**: Returns **every** incentive in the system (published, draft, deleted — no filtering), flattened into a spreadsheet-friendly shape with related data joined into comma-separated strings, ordered by slug. Intended for bulk CSV-style export.

**Request**: no params, no body.

**Response** (`200`) — `IncentiveForExport[]`:
```json
{
  "data": [
    {
      "id": "3f1b1e0a-...",
      "slug": "example-state-rebate",
      "title": "Example State Rebate",
      "reviewStatus": "PUBLISHED",
      "isDeleted": false,
      "isPublished": true,
      "isWaitlisted": false,
      "stateId": 5,
      "incentiveCategoryId": 1,
      "incentiveProductClassId": 1,
      "incentiveSourceId": 2,
      "incentiveTypeId": 3,
      "childIncentives": "child-slug-a,child-slug-b",
      "links": "Program page (https://example.gov/rebate)",
      "nonStackableIncentives": "other-incentive-slug",
      "draftIncentiveData": null,
      "createdAt": "2026-01-01T00:00:00.000Z",
      "updatedAt": "2026-02-01T00:00:00.000Z"
    }
  ]
}
```

**Notable errors**: none specific; generic 500 on unexpected failure.

**Notes**:
- `childIncentives`, `links`, and `nonStackableIncentives` are all **comma-joined strings** built from related rows, not arrays — e.g. `links` is `"<title> (<link>)"` per link joined with `,`. This is export-format-specific and differs from the array shapes returned by the other endpoints in this doc.
- No pagination — this is a full-table scan/return every time it's called.

---

## 14. Search incentives

`POST /v1/incentive/admin/incentives/search`

Controller: `src/incentive/admin/incentives/search/search.controller.ts` (`SearchController`)
Service: `IncentivesService.searchIncentives`

**Auth**: `ClerkAuthGuard`, no `@Roles`.

**Summary**: Filtered list-view search for the admin incentives table — by category, state, type, publish status, and/or a title-or-slug substring match. All filters are optional and combine with AND semantics; an empty body returns all non-deleted incentives.

**Request body** — `incentiveSearchRequestSchema` (all fields optional):
| Field | Type | Notes |
|---|---|---|
| `incentiveCategoryId` | number | |
| `includeDeleted` | boolean | when falsy/omitted, defaults to excluding `isDeleted: true` rows |
| `isPublished` | boolean | |
| `stateId` | number | |
| `titleOrSlug` | string | case-insensitive substring match against `title` OR `slug` |
| `incentiveTypeId` | number | |

**Example request**:
```json
POST /v1/incentive/admin/incentives/search
{ "stateId": 5, "isPublished": true, "titleOrSlug": "rebate" }
```

**Response** (`200`) — `IncentiveForSearchList[]`:
```json
{
  "data": [
    {
      "id": "3f1b1e0a-...",
      "slug": "example-state-rebate",
      "title": "Example State Rebate",
      "isDeleted": false,
      "isPublished": true,
      "isDraft": false,
      "isWaitlisted": false,
      "expirationDate": null,
      "state": "CA",
      "stateId": 5,
      "incentiveCategory": { "name": "Prepurchase", "color": "#00A651" },
      "incentiveType": { "name": "Rebate", "color": "#3366CC" },
      "links": [{ "link": "https://example.gov/rebate", "title": "Program page" }]
    }
  ]
}
```

**Notable errors**: malformed body → `SchemaValidationError` → HTTP 400.

**Notes**:
- `isDraft` is derived from `reviewStatus` (`true` for `DRAFT_NEW`/`DRAFT_EDIT`).
- `state` is the state's short `code` (e.g. `"CA"`), not its full name or id; can be `null` if no state relation.
- `incentiveCategory`/`incentiveType` display objects pull `color` out of each lookup row's `meta` JSON column — will throw if `meta` is missing a `color` key on a given category/type row (not expected in practice, but there's no defensive null-check there).

---

## 15. Get change history

`GET /v1/incentive/admin/incentives/:id/history`

Controller: `src/incentive/admin/incentives/change-log/change-log.controller.ts` (`ChangeLogController`)
Service: `IncentiveChangeLogService.getChangeHistory` (`src/incentive/incentive-change-log/incentive-change-log.service.ts`)

**Auth**: `ClerkAuthGuard`, no `@Roles`.

**Summary**: Returns the full audit trail of draft/publish events for an incentive — every `DRAFT_CREATED`/`DRAFT_UPDATED`/`DRAFT_CANCELLED`/`PUBLISHED`/`PUBLISHED_NEW` event logged by the endpoints above, newest first.

**Path params**: `id` (string, UUID) — required. Note this controller shares the base path `incentive/admin/incentives` (same as the delete controller in #1) and adds the `/:id/history` suffix.

**Response** (`200`) — `IncentiveChangeLogEntry[]`:
```json
{
  "data": [
    {
      "id": "log-row-id",
      "incentiveId": "3f1b1e0a-9e2e-4c9a-9f2f-2f2a1c9b1234",
      "eventType": "PUBLISHED",
      "actorType": "USER",
      "clerkUserId": "user_abc123",
      "actorDisplayName": "Jane Admin",
      "changes": [
        { "property": "amount", "currentValue": "$2,000", "newValue": "$2,500" }
      ],
      "createdAt": "2026-08-01T12:00:00.000Z"
    },
    {
      "id": "log-row-id-2",
      "incentiveId": "3f1b1e0a-9e2e-4c9a-9f2f-2f2a1c9b1234",
      "eventType": "DRAFT_CANCELLED",
      "actorType": "SNIFFER_DIFFER",
      "clerkUserId": null,
      "actorDisplayName": "Sniffer Differ",
      "changes": null,
      "createdAt": "2026-07-15T09:30:00.000Z"
    }
  ]
}
```

**Notable errors**: none specific — an unknown `id` simply returns an empty array (`{ "data": [] }`), not an error, since it's an unfiltered `findMany` with no existence check on the incentive itself.

**Notes**:
- No pagination or limit — returns every logged event for the incentive.
- `changes` is `null` for events that don't carry a field diff (e.g. `DRAFT_CANCELLED`).
- `clerkUserId`/`actorDisplayName` reflect whatever `ClerkActorDto` was resolved at the time of the original action (see the actor-attribution note at the top of this doc) — a `SNIFFER_DIFFER` actor row means that action was taken by an automated process or an admin-override-key caller with no Clerk session, not necessarily the sniffer-differ subsystem specifically.

---

## 16. Create sniffer-differ draft (new incentive)

`POST /v1/incentive/admin/incentives/sd-draft-new`

Controller: `src/incentive/admin/incentives/sd-draft-new/sd-draft-new.controller.ts` (`SdDraftNewController`)
Service: `IncentiveDraftService.createDraftWithNewIncentiveForSnifferDiffer` (`src/incentive/incentive-draft/incentive-draft.service.ts`)

**Auth**: `ClerkAuthGuard`, no `@Roles`.

**Summary**: Confirmed via code — "sd" = sniffer-differ. Creates a new draft incentive from a **minimal** payload (title, slug, state, links, plus sniffer-differ scraper config) and immediately enqueues it for the sniffer-differ content-monitoring pipeline. This is the "start monitoring a new incentive program page" action, distinct from the general-purpose new-draft endpoint (#4) which expects a fully-specified incentive.

**Request body** — `snifferDifferDraftNewIncentiveSchema`:
| Field | Type | Required | Notes |
|---|---|---|---|
| `title` | string, min 1 | yes | |
| `slug` | string, min 1 | yes | |
| `stateId` | number, min 1 | yes | |
| `links` | array of `{ id?, link, title, sortOrder?, enabledForSnifferDiffer? (default true) }`, min 1 | yes | |
| `cookieKeyValues` | array of `{ key (non-empty), value }` | no | defaults `[]`; cookies to send when the sniffer-differ scraper fetches the source page(s) |
| `customInstructions` | string \| null | no | free-text instructions passed to the sniffer-differ extraction step |

**Example request**:
```json
POST /v1/incentive/admin/incentives/sd-draft-new
{
  "title": "New State EV Rebate",
  "slug": "new-state-ev-rebate",
  "stateId": 12,
  "links": [{ "link": "https://newstate.gov/ev-rebate", "title": "Program page" }],
  "customInstructions": "Focus on the rebate amount table near the bottom of the page."
}
```

**Response** (`200`): the created Prisma `Incentive` row.

**Notable errors**: malformed body → `SchemaValidationError` → HTTP 400.

**Notes**:
- Under the hood this builds a full `DraftNewIncentiveRequest` by defaulting all the fields the minimal payload doesn't specify: `incentiveCategoryId: PREPURCHASE`, `incentiveProductClassId: VEHICLE`, `incentiveSourceId: STATE`, `incentiveTypeId: REBATE`, `isPublished: false`, `isWaitlisted: false`, `upto: false`, empty `filingSteps`, `administratorIsFilingAddress: false` — then re-parses it through `draftIncentivePayloadSchema` before persisting. These defaults are sensible starting points for a sniffer-differ-sourced state rebate but are not necessarily correct for every incentive type; an admin is expected to fill in the rest via the draft/draft-restricted endpoints before publishing.
- **Unlike endpoint #4, `isPublished` is force-set to `true` on the created row** even though `reviewStatus` is `DRAFT_NEW` — this looks like it may be intentional (so the incentive shows as "live" in some list views before its first real publish) but is a notable divergence from the general new-draft endpoint's behavior; verify against the conceptual sniffer-differ doc if this matters for your use case.
- Also creates the `SnifferDifferConfiguration` row (this time seeded with the request's `cookieKeyValues`/`customInstructions` instead of defaults) and an initial empty `IncentiveSummary` row (`criteriaSummary: ''`, `highestValue: 0`, `lowestValue: 0`).
- Writes a `DRAFT_CREATED` change-log entry, same as #4.
- After persisting, calls `QueueService.queueNewIncentiveForSnifferDiffer` (from `src/incentive/sniffer-differ/queue/queue.service.ts`) **synchronously** (awaited, not fire-and-forget like the publish endpoints' background jobs) with `exportFormat: MARKDOWN`, `useOnlyMainContent: true`, and the submitted links/slug/title — a failure here will fail the whole request even though the `Incentive` row was already committed.
