# Incentive Lookups Endpoints

These are small, read-only reference/enum-style data endpoints under `src/incentive/lookups/**`, all registered as controllers on `IncentiveModule` (`src/incentive/incentive.module.ts`) alongside the much larger admin incentive surface — there is no separate `IncentiveLookupsModule`. They exist to populate UI filters/dropdowns (e.g. "incentive category" select boxes, per-state incentive pickers) rather than to serve core business logic. All five return arrays and take no request body.

## Auth: `PartnerGuard`, not `AuthGuard` or `ClerkAuthGuard`

Unlike the two auth patterns described in `00-overview-and-conventions.md`, these five controllers use a third guard: `PartnerGuard` (`src/common/guards/partner.guard.ts`). It is much weaker than the partner bearer-token `AuthGuard` used elsewhere in `src/api/**`:

- It only checks that an `x-partner-id` header is present and is a string — **any non-empty string value is accepted**. There is no database lookup, no UUID format check, and no `isEnabled` check against a partner record.
- On success it sets `request.partnerId` to that raw header value and allows the request through.
- On failure (header missing or not a string) `canActivate` returns `false`. NestJS's guard consumer converts that into a thrown `ForbiddenException`, which is then caught by each controller's `@UseFilters(SentryFilter)`. Because `SentryFilter` only special-cases `AtlasError` and `SchemaValidationError` (see `00-overview-and-conventions.md`), a plain `ForbiddenException` falls through to the generic branch, which **does not read `exception.getStatus()`** — it leaves `responseStatus` at its default of `500`. So a missing/invalid `x-partner-id` header on these routes produces **`HTTP 500`**, not `401`/`403`, with body:
  ```json
  { "errors": [{ "detail": "Forbidden resource", "source": { "pointer": "/v1/incentive/lookups/incentive-category" }, "title": "Internal Server Error" }] }
  ```
- These controllers are **not** wrapped in `PartnerApiTrackingInterceptor`, so calls here are not recorded in partner API usage tracking even though they share the `x-partner-id` header convention.

Every endpoint below requires:

```
x-partner-id: <any-non-empty-string>
```

## Shared response shape: `LookupItem`

Four of the five endpoints (`incentive-category`, `incentive-product-class`, `incentive-source`, `incentive-type`) return `LookupItem[]`, and `incentives-by-state` also returns `LookupItem[]` (just populated from a different source table). `LookupItem` is defined in `src/incentive/interfaces/lookup-item.interface.ts`:

```ts
interface LookupItem {
  id: number | string;
  name: string;
}
```

- For the four enum-style lookups, `id` is the reference table's integer primary key and `name` is that row's `displayName` column (a human-readable label — **not** the internal `name`/slug column also present on those tables).
- For `incentives-by-state`, `id` is the incentive's UUID primary key and `name` is the incentive's `slug` (there is no `displayName` on the `Incentive` model itself), so despite the shared shape the semantics of `name` differ for that one endpoint.
- All four category/type/source/product-class lookups are backed by an in-memory `CACHE_MANAGER` cache with a 1-hour TTL (cache keys defined in `src/incentive/cache-keys.ts`: `incentiveCategoriesLookup`, `incentiveProductClassesLookup`, `incentiveSourcesLookup`, `incentiveTypesLookup`). Newly added/edited reference rows can take up to an hour to show up in these responses. `incentives-by-state` is **not** cached — it hits Postgres on every call.

Response envelope for all endpoints follows the standard `{ "data": ... }` / `{ "errors": [...] }` shape from `00-overview-and-conventions.md`.

---

## `GET /v1/incentive/lookups/incentive-category`

**Auth:** `PartnerGuard` (`x-partner-id` header, any string)

**Summary:** Returns all incentive categories for use in filters/dropdowns.

**Path params:** none
**Query params:** none

**Example request:**
```
GET /v1/incentive/lookups/incentive-category
x-partner-id: my-partner-key
```

**Response shape:** `{ "data": LookupItem[] }` — one entry per row in the `incentive_categories` table, `id` = `IncentiveCategory.id` (int), `name` = `IncentiveCategory.displayName`.

**Example response:**
```json
{
  "data": [
    { "id": 1, "name": "Rebate" },
    { "id": 2, "name": "Tax Credit" },
    { "id": 3, "name": "Grant" }
  ]
}
```

**Notable errors:**
- Missing/invalid `x-partner-id` header → `HTTP 500`, `{ "errors": [{ "detail": "Forbidden resource", "title": "Internal Server Error", ... }] }` (see guard note above).
- Any unexpected database error is caught by `SentryFilter`'s generic branch → `HTTP 500` with `title: "Internal Server Error"`.

---

## `GET /v1/incentive/lookups/incentive-product-class`

**Auth:** `PartnerGuard` (`x-partner-id` header, any string)

**Summary:** Returns all incentive product classes for use in filters/dropdowns.

**Path params:** none
**Query params:** none

**Example request:**
```
GET /v1/incentive/lookups/incentive-product-class
x-partner-id: my-partner-key
```

**Response shape:** `{ "data": LookupItem[] }` — one entry per row in the `incentive_product_classes` table, `id` = `IncentiveProductClass.id` (int), `name` = `IncentiveProductClass.displayName`.

**Example response:**
```json
{
  "data": [
    { "id": 1, "name": "New Vehicle" },
    { "id": 2, "name": "Used Vehicle" },
    { "id": 3, "name": "Charging Equipment" }
  ]
}
```

**Notable errors:**
- Missing/invalid `x-partner-id` header → `HTTP 500` (see guard note above).
- Unexpected database error → `HTTP 500`, generic `SentryFilter` envelope.

---

## `GET /v1/incentive/lookups/incentive-source`

**Auth:** `PartnerGuard` (`x-partner-id` header, any string)

**Summary:** Returns all incentive sources (the administering/funding entity type) for use in filters/dropdowns.

**Path params:** none
**Query params:** none

**Example request:**
```
GET /v1/incentive/lookups/incentive-source
x-partner-id: my-partner-key
```

**Response shape:** `{ "data": LookupItem[] }` — one entry per row in the `incentive_sources` table, `id` = `IncentiveSource.id` (int), `name` = `IncentiveSource.displayName`.

**Example response:**
```json
{
  "data": [
    { "id": 1, "name": "Federal" },
    { "id": 2, "name": "State" },
    { "id": 3, "name": "Utility" }
  ]
}
```

**Notable errors:**
- Missing/invalid `x-partner-id` header → `HTTP 500` (see guard note above).
- Unexpected database error → `HTTP 500`, generic `SentryFilter` envelope.

---

## `GET /v1/incentive/lookups/incentive-type`

**Auth:** `PartnerGuard` (`x-partner-id` header, any string)

**Summary:** Returns all incentive types for use in filters/dropdowns.

**Path params:** none
**Query params:** none

**Example request:**
```
GET /v1/incentive/lookups/incentive-type
x-partner-id: my-partner-key
```

**Response shape:** `{ "data": LookupItem[] }` — one entry per row in the `incentive_types` table, `id` = `IncentiveType.id` (int), `name` = `IncentiveType.displayName`.

**Example response:**
```json
{
  "data": [
    { "id": 1, "name": "Rebate" },
    { "id": 2, "name": "Tax Credit" },
    { "id": 3, "name": "Discount" }
  ]
}
```

**Notable errors:**
- Missing/invalid `x-partner-id` header → `HTTP 500` (see guard note above).
- Unexpected database error → `HTTP 500`, generic `SentryFilter` envelope.

---

## `GET /v1/incentive/lookups/incentives-by-state/{stateId}`

**Auth:** `PartnerGuard` (`x-partner-id` header, any string)

**Summary:** Returns all incentives belonging to a given state, for use in a per-state incentive picker. Backed directly by `IncentivesService.getIncentivesByStateForLookup` (`src/incentive/incentive.service.ts`) — not one of the per-lookup-table services, and not cached.

**Path params:**
- `stateId` (required, path segment) — the **numeric** `State.id` primary key (e.g. `6`), **not** the two-letter state code (e.g. `CA`). Must parse as an integer via `parseInt(stateId, 10)`.

**Query params:** none

**Example request:**
```
GET /v1/incentive/lookups/incentives-by-state/6
x-partner-id: my-partner-key
```

**Response shape:** `{ "data": LookupItem[] }` where, for this endpoint only, `id` is the incentive's UUID (`Incentive.id`) and `name` is the incentive's `slug` (not a `displayName`). Results are ordered by `slug` ascending.

**Example response:**
```json
{
  "data": [
    { "id": "0c2b6b3a-2f0a-4d9e-9c1e-9a2e6a4b1234", "name": "ca-clean-vehicle-rebate" },
    { "id": "7e4f2a10-88b1-4a3c-9c77-1d5e2f9a5678", "name": "ca-ev-charger-rebate" }
  ]
}
```

**Notable behavior / caveats:**
- The underlying query (`prisma.incentive.findMany({ where: { stateId } })`) filters only on `stateId`. It does **not** filter on `isPublished`, `isDeleted`, or `reviewStatus` — draft, unpublished, and soft-deleted incentives for that state are included in the result. Confirmed by `incentives-by-state.controller.spec.ts` ("should return incentives regardless of publish/delete status when service includes them"). Callers should not treat this list as "only live/published incentives."
- An unknown but numeric `stateId` (no incentives, or no such state) returns `HTTP 200` with `{ "data": [] }` — it does not 404.

**Notable errors:**
- `stateId` fails `parseInt` (e.g. `abc`, empty string) → the controller throws a plain `Error('Invalid state ID - must be a number')` synchronously. This is not an `AtlasError`/`SchemaValidationError`, so `SentryFilter`'s generic branch handles it: `HTTP 500` with body:
  ```json
  { "errors": [{ "detail": "Invalid state ID - must be a number", "source": { "pointer": "/v1/incentive/lookups/incentives-by-state/abc" }, "title": "Internal Server Error" }] }
  ```
  Note this is a plain-`Error` 500, not a `400 Bad Request`, despite being caller input validation.
- Missing/invalid `x-partner-id` header → `HTTP 500` (see guard note above).
