# Vehicle Admin Endpoints

This document covers the vehicle-management admin HTTP surface: `src/vehicle/admin/**`, mounted under `/v1/vehicle/admin/*`. See [00-overview-and-conventions.md](00-overview-and-conventions.md) for shared conventions (response envelope, `ClerkAuthGuard`, URI versioning) — this file assumes that context and only calls out behavior specific to these endpoints.

All endpoints in this document use the **Admin API** surface: protected by `ClerkAuthGuard`, mounted with NestJS URI versioning (paths below already include the `/v1` prefix). **None of these controllers declare a `@Roles(...)` requirement** — every endpoint just requires any authenticated Clerk session (or the `ADMIN_OVERRIDE_KEY` bearer token), not a specific role from `UserRoles` (`admin` / `superAdmin` / `user`, `src/enums/auth.enum.ts`).

A number of controllers also stack `PartnerGuard` (`src/common/guards/partner.guard.ts`) alongside `ClerkAuthGuard`. `PartnerGuard` requires an `x-partner-id` header (any non-empty string); if present it sets `request.partnerId` and allows the request, otherwise it returns `false` (→ `403 Forbidden`). This is a different mechanism from the partner-facing `AuthGuard` bearer-token auth described in the overview doc — here it's just a required header read by an internally-trusted admin caller (the admin dashboard), not a validated partner-token lookup. Endpoints that use `req.partnerId` in their handler have `PartnerGuard` applied; endpoints that don't need a partner context omit it.

## Two parallel hierarchies: Vehicle vs. Vehicle-Trim

The vehicle catalog has two levels, each with its own admin sub-resource and its own draft/publish/sort-order lifecycle:

- **Vehicle** (`vehicle/admin/vehicle/**`) — the model/year/make level, e.g. "2024 Tesla Model 3". Backed by the Prisma `Vehicle` model (`prisma/schemas/vehicle.prisma`). Has `makeId`, `bodyTypeId`, `fuelType`, `year`, `slug`, and a `vehicleTrims` relation.
- **Vehicle-Trim** (`vehicle/admin/vehicle-trim/**`) — a specific trim configuration under a `Vehicle`, e.g. "Model 3 Long Range AWD". Backed by the Prisma `VehicleTrim` model, which has a required `vehicleId` foreign key back to its parent `Vehicle`, plus trim-specific fields (`trimName`/`name`, `msrp`, `batterySizeKwh`, `electricRangeInMilesEpa`, `mpg`/`mpgE`, `seats`, etc.).

Both resources implement the **same draft → review → publish lifecycle**, mirrored almost field-for-field:

| Concern | Vehicle | Vehicle-Trim |
|---|---|---|
| List/delete | `GET /v1/vehicle/admin/vehicle`, `DELETE /v1/vehicle/admin/vehicle/:id` | `DELETE /v1/vehicle/admin/vehicle-trim/:id` (no list endpoint — trims come back nested in the vehicle list) |
| Start/edit draft | `POST` / `PUT /v1/vehicle/admin/vehicle/draft` | `POST` / `PUT /v1/vehicle/admin/vehicle-trim/draft` |
| Cancel draft | `PATCH /v1/vehicle/admin/vehicle/draft-cancel/:id` | `PATCH /v1/vehicle/admin/vehicle-trim/draft-cancel/:id` |
| Publish | `POST /v1/vehicle/admin/vehicle/publish` | `POST /v1/vehicle/admin/vehicle-trim/publish` |
| Reorder | `POST /v1/vehicle/admin/vehicle/sort-order` | `POST /v1/vehicle/admin/vehicle-trim/sort-order` |

Both use the same `ReviewStatus` enum (`prisma/generated/prisma/enums.ts`): `DRAFT_NEW`, `DRAFT_EDIT`, `PUBLISHED`, `REVIEW`, `DELETED`. This is the same draft → review → publish shape used by the incentives admin endpoints (`src/incentive/admin/incentives/{draft,draft-cancel,publish}`) — see that doc for the general pattern if you need it explained in more depth; this document only describes the vehicle/vehicle-trim-specific mechanics.

**Draft lifecycle mechanics** (identical for both resources, implemented in `VehicleService`/`VehicleTrimService`):
- Creating a brand-new record via the draft endpoint (no `id` in the body) inserts a real row immediately with `reviewStatus: DRAFT_NEW` and copies the submitted payload into a `draftVehicleData`/`draftVehicleTrimData` JSON column.
- Editing an existing **published** record via the draft endpoint does *not* mutate the live row — it stores the edits in the `draftVehicleData`/`draftVehicleTrimData` JSON column and flips `reviewStatus` to `DRAFT_EDIT`, leaving the published fields untouched until publish.
- Editing an existing record that's already in a draft state (`DRAFT_NEW`/`DRAFT_EDIT`) just overwrites the draft JSON column in place.
- **Cancel**: for `DRAFT_NEW` records, cancel hard-deletes the row (it never had a published version). For `DRAFT_EDIT` records, cancel discards the draft JSON (`{}`) and flips `reviewStatus` back to `PUBLISHED`, restoring the previously-live data.
- **Publish**: if the DTO has an `id`, the draft JSON is discarded, the submitted fields are written directly onto the row, `lastPublishedAt` is set to now, and `reviewStatus` becomes `PUBLISHED`. If the DTO has no `id` (publishing brand new, skipping the draft step entirely), a new row is created directly in `PUBLISHED` state.
- Every mutation calls `VehicleCacheService.resetCache()` afterward — reads are served from a process cache (`ENABLE_VEHICLE_CACHE` env-gated, 24h TTL) of all non-deleted vehicles + trims, so admin writes must invalidate it or subsequent reads (including the public API surfaces that read the same cache) would be stale.
- Vehicles/trims are never hard-deleted via the "delete" endpoints — those set `isDeleted: true` and `reviewStatus: DELETED` (soft delete). Only `DRAFT_NEW` cancellation hard-deletes.

### A note on error responses in this document

Per the overview doc, `@UseFilters(SentryFilter)` catches *all* unhandled exceptions per-controller, not just typed HTTP exceptions. Its `catch()` only special-cases `AtlasError` and `SchemaValidationError` (→ `400`); everything else — including plain `Error`s and NestJS's `NotFoundException` thrown by the vehicle/body-type/make services below — falls through to the generic branch and comes back as **`500 Internal Server Error`** with an error envelope, not the semantically-matching status code (e.g. `404`). This document notes where services throw `NotFoundException`/`Error` so you know what triggers it, but the HTTP status will be `500` unless otherwise noted.

The one exception in this endpoint set is `POST /v1/vehicle/admin/vehicle-trim/publish`, which wraps its own body in try/catch and calls `responseService.errorResponse(...)` directly instead of throwing — so its errors come back as **`200 OK`** with an `errors` envelope (see that section below).

---

## Body Type / Make / Partner / User

Simple reference-data and account CRUD endpoints. All four use `ClerkAuthGuard`; only `UserController` also stacks `PartnerGuard`.

### Body Type

Backed by `BodyTypeService` (`src/vehicle/body-type/body-type.service.ts`), cached for 24h under cache key `CACHE_KEYS.ALL_BODY_TYPES` and invalidated via `@InvalidateCache(...)` on every write.

#### `GET /v1/vehicle/admin/body-type`
- **Auth**: `ClerkAuthGuard`, no role restriction.
- **Summary**: List all non-deleted body types (SUV, Sedan, Truck, etc.), ordered by name ascending.
- **Params**: none.
- **Response**: `{ "data": BodyTypeResponseDto[] }`
- **Example response**:
```json
{
  "data": [
    { "id": 1, "name": "Hatchback", "isDeleted": false },
    { "id": 2, "name": "SUV", "isDeleted": false }
  ]
}
```
- **Notes**: Served from cache when warm; the whole list is cached as one entry, not per-item.

#### `GET /v1/vehicle/admin/body-type/:id`
- **Auth**: `ClerkAuthGuard`.
- **Summary**: Get a single body type by numeric id.
- **Path params**: `id` (number, not pipe-validated — passed through as-is to an in-memory `.find()` over the cached list).
- **Response**: `{ "data": BodyTypeResponseDto }`
- **Errors**: Throws `NotFoundException('Body type not found')` if no match — per the note above, this surfaces as **`500`**, not `404`.

#### `POST /v1/vehicle/admin/body-type`
- **Auth**: `ClerkAuthGuard`.
- **Summary**: Create a new body type.
- **Body** (`createBodyTypeSchema` = `bodyTypeSchema.omit({ id, isDeleted })`):
```json
{ "name": "Wagon" }
```
- **Example response**: `{ "data": { "id": 12, "name": "Wagon", "isDeleted": false } }`
- **Errors**: `400` (`SchemaValidationError`) if `name` is missing/not a string.

#### `PUT /v1/vehicle/admin/body-type`
- **Auth**: `ClerkAuthGuard`.
- **Summary**: Update a body type. Body includes `id`.
- **Body** (`updateBodyTypeSchema` = `bodyTypeSchema.omit({ isDeleted })`): `{ "id": 12, "name": "Station Wagon" }`
- **Response**: `{ "data": BodyTypeResponseDto }`

#### `DELETE /v1/vehicle/admin/body-type/:id`
- **Auth**: `ClerkAuthGuard`.
- **Summary**: Soft-delete a body type (`isDeleted: true`); id is `ParseIntPipe`-validated (returns NestJS's standard `400` if non-numeric, before the handler runs).
- **Response**: `{ "data": true }` (the `isDeleted` flag on the updated row).

### Make

Backed by `MakeService` (`src/vehicle/make/make.service.ts`) — structurally identical to Body Type: same cache pattern (`CACHE_KEYS.ALL_MAKES`), same schema shape (`id`, `name`, `isDeleted`).

#### `GET /v1/vehicle/admin/make`
List all non-deleted makes, ordered by name. Response: `{ "data": MakeResponseDto[] }`, e.g. `{ "data": [{ "id": 3, "name": "Tesla", "isDeleted": false }] }`.

#### `GET /v1/vehicle/admin/make/:id`
Get one make by id (`ParseIntPipe`-validated, unlike body-type's unvalidated `:id`). Throws `NotFoundException('Make not found')` on miss → surfaces as `500` per the note above.

#### `POST /v1/vehicle/admin/make`
Create a make. Body: `{ "name": "Rivian" }` (`createMakeSchema`). Response: `{ "data": MakeResponseDto }`.

#### `PUT /v1/vehicle/admin/make`
Update a make. Body: `{ "id": 3, "name": "Tesla, Inc." }` (`updateMakeSchema`).

#### `DELETE /v1/vehicle/admin/make/:id`
Soft-delete (`isDeleted: true`). `id` is `ParseIntPipe`-validated. Response: `{ "data": true }`.

All four Make endpoints share Body Type's auth (`ClerkAuthGuard`, no role) and error-status caveats.

### Partner

Backed by `PartnerService` (`src/vehicle/partner/partner.service.ts`). A "partner" here is the same entity that owns `AuthGuard`'s bearer tokens on the public API surface (`src/api/**`) — this controller is how those partner records (and their tokens) are administered. All four handlers explicitly request `includeToken = true`, so **unlike the public-facing partner lookups elsewhere in the codebase, every response here includes the partner's raw bearer `token`.**

#### `POST /v1/vehicle/admin/partner`
- **Auth**: `ClerkAuthGuard`.
- **Summary**: Create a new partner. Server generates both `id` and `token` as fresh UUIDs (client-supplied values are ignored/omitted from the schema).
- **Body** (`addPartnerSchema` = full schema minus `id`/`token`):
```json
{
  "name": "Acme Motors",
  "siteTitle": "Acme EV Finder",
  "domain": "acme.example.com",
  "logo": "https://cdn.example.com/acme-logo.png",
  "makeId": 3,
  "isEnabled": true
}
```
- **Response**: `{ "data": PartnerAdminDto }` — includes generated `id` and `token`.

#### `GET /v1/vehicle/admin/partner`
List all partners (no filter on `isEnabled`/deleted — there's no soft-delete concept for partners). Response: `{ "data": PartnerAdminDto[] }`, each including `token`.

#### `GET /v1/vehicle/admin/partner/:id`
Get one partner by UUID `id` (no pipe validation — a malformed UUID falls through to Prisma, which throws, then a plain `Error('Partner with id ... not found')` if the row genuinely doesn't exist). Both cases surface as `500`.

#### `PUT /v1/vehicle/admin/partner`
Update a partner. Body: full `partnerSchema` (`updatePartnerSchema`), including `id` and `token` — so this endpoint can also be used to rotate/overwrite a partner's token by supplying a new one.

- **Notes**: There is no `DELETE` endpoint for partners in this controller — disabling a partner is done via `PUT` with `isEnabled: false`.

### User

Backed by `UserService` (`src/vehicle/user/user.service.ts`). Represents admin-dashboard user accounts tied to a partner (distinct from the `User` role in `UserRoles`/Clerk metadata). Every handler except `getUserById`/`updateUser` reads `req.partnerId`, which is why this controller stacks **both** `ClerkAuthGuard` and `PartnerGuard` — callers must send both a valid Clerk bearer token *and* an `x-partner-id` header.

#### `POST /v1/vehicle/admin/user`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard` (requires `x-partner-id` header).
- **Summary**: Create a new admin-dashboard user for the calling partner. Creates the user in **Clerk** first (via `ClerkService.createClerkUser`, with `publicMetadata.partnerId` set), then inserts a row in the local `User` table linked to that Clerk id, then posts a Slack notification to the `cmsUsers` channel.
- **Body** (`addUserSchema` = `userSchema.omit({ clerkId, id })`):
```json
{
  "email": "jane@partner.com",
  "firstName": "Jane",
  "lastName": "Doe",
  "partnerId": "b6b1f8b0-....-....-....-............"
}
```
  Note `partnerId` is both in the body and implied by the `x-partner-id` header — the header's value is what's actually used to attribute the Clerk user and create the row; the body's `partnerId` is validated by the schema but not read by `addUser`.
- **Response**: `{ "data": User }`
- **Errors**: Throws a plain `Error('User already exists')` if a user with that email already exists (case-insensitive check) → `500`. If Clerk user creation fails, that error also propagates → `500`.

#### `DELETE /v1/vehicle/admin/user/:id`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard`.
- **Summary**: Delete a user — removes them from Clerk (`deleteClerkUser`) and from the local table, then posts a Slack notification.
- **Response**: `{ "data": true }`

#### `GET /v1/vehicle/admin/user`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard`.
- **Summary**: List all users belonging to the partner in `x-partner-id`.
- **Response**: `{ "data": User[] }`

#### `GET /v1/vehicle/admin/user/:id`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard` (guard still applies at the controller level even though the handler doesn't use `partnerId`).
- **Summary**: Get one user by id, regardless of partner.
- **Errors**: Throws plain `Error('User not found')` → `500`.

#### `PUT /v1/vehicle/admin/user`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard`.
- **Summary**: Update a user's Clerk profile (email/first/last name via `ClerkService.updateClerkUser`) and the local row.
- **Body** (`updateUserSchema` = full `userSchema`, including `id` and `clerkId`).
- **Notes**: `phoneNumber`/`currentPhoneNumber` are hardcoded to `''` when calling Clerk — this endpoint cannot update a user's phone number.

---

## Vehicle-Trim

Base path `vehicle/admin/vehicle-trim`. Backed by `VehicleTrimService` (`src/vehicle/vehicle-trim/vehicle-trim.service.ts`) plus, for publish, `VehicleService`. See "Two parallel hierarchies" above for the draft/publish lifecycle shared with Vehicle.

### `DELETE /v1/vehicle/admin/vehicle-trim/:id`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard` (controller-level; handler itself doesn't read `partnerId`).
- **Summary**: Soft-delete a vehicle trim.
- **Path params**: `id` (string, VehicleTrim UUID).
- **Behavior**: Sets `isDeleted: true` and `reviewStatus: DELETED`; looks the trim up first via the vehicle cache (throws if not found), then resets the cache after the update.
- **Response**: `{ "data": true }`
- **Errors**: Not-found lookup throws a plain `Error` → surfaces as `500`.

### `GET /v1/vehicle/admin/vehicle-trim/backup-car`
- **Auth**: `ClerkAuthGuard` only (no `PartnerGuard`).
- **Summary**: List every vehicle trim that has a non-null `backupCarId`.
- **Response**: `{ "data": VehicleTrimWithBackupCarIdDto[] }` — each item is just `{ id: string, backupCarId: number }`.
- **Example response**:
```json
{ "data": [{ "id": "3f2c...-trim-uuid", "backupCarId": 4821 }] }
```
- **Notes**: `backupCarId` is an integer reference on the `VehicleTrim` row pointing at a record in an external/legacy data source (a "backup car"). It isn't joined against anything else in this codebase, and both the service method (`getAllVehicleTrimsWithBackupCarId`) and its DTO carry an explicit `// TODO: This is a temporary function/interface` comment in source — treat it as a stopgap integration point rather than a stable concept, and don't assume what consumes it beyond what's in this repo.

### `POST /v1/vehicle/admin/vehicle-trim/draft`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard`.
- **Summary**: Start a **new** vehicle trim as a draft (`reviewStatus: DRAFT_NEW`) under a parent vehicle.
- **Body** (`addDraftVehicleTrimSchema`): requires `name`, `slug`, `vehicleId` (parent `Vehicle` id); everything else (`msrp`, `batterySizeKwh`, `electricRangeInMilesEpa`, `mpg`, `mpgE`, `seats`, `thirdRow`, `awdFwd`, `connectionTypes`, `totalRangeInMiles`, `image`, `baseModelMsrp`, `grossVehicleWeightRating`, `kwhPer100MilesEpa`) is optional/nullable.
```json
{
  "vehicleId": "9a11...-vehicle-uuid",
  "name": "Long Range AWD",
  "slug": "long-range-awd",
  "msrp": 47990,
  "batterySizeKwh": 75,
  "electricRangeInMilesEpa": 333
}
```
- **Response**: `{ "data": VehicleTrim }` (raw Prisma `VehicleTrim` row, `reviewStatus: "DRAFT_NEW"`, `sortOrder: -1` until reordered).
- **Notes**: Runs in a Prisma `$transaction`: creates the row, then immediately writes the same payload into `draftVehicleTrimData`. Afterward calls `reorderVehicleTrims(vehicleId)`, which re-sequences every trim under that vehicle (`sortOrder` 0..n by current order) via one bulk SQL `UPDATE ... FROM (VALUES ...)`, and resets the vehicle cache.

### `PUT /v1/vehicle/admin/vehicle-trim/draft`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard`.
- **Summary**: Edit a draft, or start editing an already-published trim as a new draft. Requires `id`.
- **Body** (`editDraftVehicleTrimSchema` = `addDraftVehicleTrimSchema` minus `vehicleId`, plus required `id`).
- **Behavior**: Looks up the current trim's `reviewStatus`. If `PUBLISHED`, writes the submitted fields into `draftVehicleTrimData` and flips `reviewStatus` to `DRAFT_EDIT` (published row itself is untouched). If already `DRAFT_NEW`/`DRAFT_EDIT`, just overwrites `draftVehicleTrimData` in place (status unchanged).
- **Response**: `{ "data": VehicleTrim }` (the updated row, including `reviewStatus` and `draftVehicleTrimData`).

### `PATCH /v1/vehicle/admin/vehicle-trim/draft-cancel/:id`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard`.
- **Summary**: Discard a trim's draft state.
- **Path params**: `id` (VehicleTrim UUID).
- **Behavior**: If the trim is `DRAFT_NEW`, hard-deletes the row (it never had a published counterpart). Otherwise, clears `draftVehicleTrimData` to `{}` and sets `reviewStatus` back to `PUBLISHED`, restoring the last-published values.
- **Response**: `{ "data": true }`

### `POST /v1/vehicle/admin/vehicle-trim/publish`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard`.
- **Summary**: Publish a vehicle trim, either finalizing an existing draft (body has `id`) or publishing brand-new without ever having drafted it (no `id`).
- **Body**: `PublishBevVehicleTrimDto | PublishPhevVehicleTrimDto | PublishHevVehicleTrimDto` — **not validated with `@ValidatedBody`**; instead the raw body is read via `@Body()`, and the handler looks up the parent `Vehicle`'s `fuelType` (must resolve via `vehicleId` in the body — `404`-shaped "vehicle not found" is actually a thrown plain `Error`) to pick which of three Zod schemas to `.parse()` against:
  - `FuelType.BEV` → `publishBevVehicleTrimSchema` (`mpg` optional/nullable)
  - `FuelType.PHEV` → `publishPhevVehicleTrimSchema` (`mpg` required, `.min(1)`)
  - `FuelType.HEV` → `publishHevVehicleTrimSchema` (several EV-only fields like `batterySizeKwh`, `electricRangeInMilesEpa`, `connectionTypes`, `kwhPer100MilesEpa`, `mpgE` become optional/nullable)
  All three schemas require `baseModelMsrp`, `batterySizeKwh`* , `electricRangeInMilesEpa`*, `kwhPer100MilesEpa`*, `mpgE`*, `msrp`, `name`, `slug`, `totalRangeInMiles`, `vehicleId` (fields marked `*` are relaxed for HEV as noted above).
```json
{
  "vehicleId": "9a11...-vehicle-uuid",
  "name": "Long Range AWD",
  "slug": "long-range-awd",
  "msrp": 47990,
  "baseModelMsrp": 44990,
  "batterySizeKwh": 75,
  "electricRangeInMilesEpa": 333,
  "kwhPer100MilesEpa": 26,
  "mpgE": 129,
  "totalRangeInMiles": 333
}
```
- **Response** (success): `{ "data": VehicleTrim }`.
- **Behavior**: If `id` present → `publishVehicleTrimWithDraft`: verifies parent vehicle exists, clears `draftVehicleTrimData`, sets `lastPublishedAt`/`updatedAt` to now, `reviewStatus: PUBLISHED`, writes submitted fields onto the row. If no `id` → `publishNewVehicleTrimNoDraft`: rejects if a trim with the same `slug` already exists for the same `partnerId` (from `req.partnerId`), otherwise creates a new row directly as `PUBLISHED`, then reorders trims under the parent vehicle.
- **Errors — non-standard shape**: This handler wraps its whole body in try/catch. On *any* error (fuel-type lookup failure, Zod parse failure, duplicate slug, etc.) it does **not** rethrow — it calls `responseService.errorResponse([...])` directly and returns it, so the HTTP status is **`200 OK`**, not `400`/`500`. The error envelope's `title` is always `"publishVehicleTrim"` and `source.pointer` is always the fixed string `"admin/vehicle-trim/publish"` (not the request URL, unlike `SentryFilter`'s error envelopes elsewhere). Zod validation failures are pre-formatted into a human-readable message via `ErrorService.formatSchemaError` and wrapped in a `SchemaValidationError` before being caught by this same catch block (so even "the fuel-type-specific schema didn't validate" comes back as `200` with an error body, not `400`).

### `POST /v1/vehicle/admin/vehicle-trim/sort-order`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard`.
- **Summary**: Bulk-set `sortOrder` for a set of vehicle trims (e.g. after a drag-and-drop reorder in the admin UI).
- **Body**: `UpdateVehicleTrimSortOrderDto[]` — **note this uses plain `@Body()`, not `@ValidatedBody`**, so it is not Zod-validated at the HTTP layer despite `updateVehicleTrimSortOrderSchema` existing in the interface file.
```json
[
  { "id": "3f2c...-trim-uuid-1", "sortOrder": 0 },
  { "id": "3f2c...-trim-uuid-2", "sortOrder": 1 }
]
```
- **Behavior**: Single bulk SQL `UPDATE vehicle_trims ... FROM (VALUES ...)` statement (not a per-row transaction loop — the source comments note this replaced a slower per-row `$transaction` loop that could exceed Prisma's interactive-transaction timeout on large lists), then resets the vehicle cache. An empty array just resets the cache and returns.
- **Response**: `{ "data": true }`

---

## Vehicle

Base path `vehicle/admin/vehicle`. Backed by `VehicleService` (`src/vehicle/vehicle.service.ts`), which also depends on `VehicleTrimService` for draft-data formatting. Same draft/publish/sort-order shape as Vehicle-Trim above, one level up the hierarchy.

### `GET /v1/vehicle/admin/vehicle`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard`.
- **Summary**: List every vehicle for the calling partner (`x-partner-id`), **with draft data overlaid** — this is the admin-dashboard "edit" view, not the public catalog view.
- **Behavior** (`getVehiclesAndTrimsUsingDraftData`): reads all cached vehicles+trims, filters to the partner, then for each vehicle: (1) formats/sorts its nested trims using `formatAndSortVehicleTrimsUsingDraftData` — for any trim in `DRAFT_EDIT`/`DRAFT_NEW`, the trim's *draft* JSON blob is shown in place of its published fields; (2) if the vehicle itself isn't `PUBLISHED`, the vehicle's own top-level fields (`bodyTypeId`, `fuelType`, `makeId`, `manufacturerUrl`, `name`, `slug`, `year`) are similarly overlaid from `draftVehicleData`.
- **Response**: `{ "data": VehicleDto[] }`, each with a nested `vehicleTrims: VehicleTrimDto[]`.
- **Example response** (abbreviated):
```json
{
  "data": [
    {
      "id": "9a11...-vehicle-uuid",
      "name": "Model 3",
      "slug": "model-3",
      "year": 2024,
      "make": "Tesla",
      "makeId": 3,
      "bodyType": "Sedan",
      "bodyTypeId": 5,
      "fuelType": "BEV",
      "reviewStatus": "PUBLISHED",
      "vehicleTrims": [
        { "id": "3f2c...-trim-uuid", "trimName": "Long Range AWD", "trimSlug": "long-range-awd", "reviewStatus": "PUBLISHED", "msrp": 47990 }
      ]
    }
  ]
}
```
- **Notes**: Because this reads from the shared vehicle cache and overlays draft JSON in-memory (on a deep-cloned copy), it never mutates the cache itself — the overlay is recomputed on every call.

### `DELETE /v1/vehicle/admin/vehicle/:id`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard` (handler doesn't use `partnerId`).
- **Summary**: Soft-delete a vehicle (`isDeleted: true`, `reviewStatus: DELETED`). Does **not** cascade to its trims — child `VehicleTrim` rows are left as-is (though they'd no longer surface via cache reads that filter on the parent vehicle being non-deleted).
- **Response**: `{ "data": true }`
- **Errors**: Plain `Error` if the vehicle id doesn't exist → `500`.

### `POST /v1/vehicle/admin/vehicle/draft`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard`.
- **Summary**: Start a new vehicle as a draft, **or** (if `id` is present in the body) turn an existing published vehicle into a draft edit — unlike the Vehicle-Trim draft endpoint, both "new" and "edit-existing" are handled by the same `POST`, keyed on whether `id` is present, not split across `POST`/`PUT`.
- **Body** (`addDraftVehicleSchema`): requires `makeId`, `name` (min length 1), `slug` (min length 1), `year`; `bodyTypeId`, `fuelType`, `id` optional.
```json
{ "makeId": 3, "name": "Model Y", "slug": "model-y", "year": 2025, "bodyTypeId": 2, "fuelType": "BEV" }
```
- **Response**: `{ "data": VehicleDto }`
- **Behavior**: No `id` → creates a new row (`reviewStatus: DRAFT_NEW`, `sortOrder: -1`) inside a transaction, writes the same payload into `draftVehicleData`, then reorders all of that partner's vehicles. Rejects with a plain `Error` if a vehicle with the same `slug` already exists for the partner. With `id` → writes the payload into `draftVehicleData` and sets `reviewStatus: DRAFT_EDIT` on the existing row (published fields untouched).

### `PUT /v1/vehicle/admin/vehicle/draft`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard`.
- **Summary**: Edit an existing draft in place (`id` required).
- **Body** (`editDraftVehicleSchema` = `addDraftVehicleSchema` with `id` required).
- **Behavior**: Overwrites `draftVehicleData` and forces `reviewStatus: DRAFT_EDIT`, regardless of the row's prior status (so calling this on a `DRAFT_NEW` row also flips it to `DRAFT_EDIT` — worth knowing since it differs subtly from Vehicle-Trim's equivalent, which leaves `DRAFT_NEW` alone).
- **Errors**: If the `id` doesn't resolve, throws a plain `Error` (message includes the attempted slug) → `500`.
- **Response**: `{ "data": VehicleDto }`

### `PATCH /v1/vehicle/admin/vehicle/draft-cancel/:id`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard`.
- **Summary**: Discard a vehicle's draft state — same semantics as the Vehicle-Trim version: hard-delete if `DRAFT_NEW`, otherwise clear `draftVehicleData` and revert to `PUBLISHED`.
- **Response**: `{ "data": true }`
- **Errors**: Plain `Error` if the vehicle id doesn't exist → `500`.

### `POST /v1/vehicle/admin/vehicle/publish`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard`.
- **Summary**: Publish a vehicle — finalizing a draft (`id` present) or publishing brand-new (`id` absent).
- **Body** (`publishVehicleSchema` = `addDraftVehicleSchema` with `bodyTypeId`, `fuelType` (min length 1), `year` all required) — **this one *is* validated via `@ValidatedBody`**, unlike its Vehicle-Trim counterpart which hand-rolls fuel-type-conditional validation.
```json
{ "makeId": 3, "name": "Model Y", "slug": "model-y", "year": 2025, "bodyTypeId": 2, "fuelType": "BEV" }
```
- **Response**: `{ "data": VehicleDto }` — unlike Vehicle-Trim's publish endpoint, this one does **not** self-catch errors. A duplicate-slug or not-found error thrown here propagates normally to `SentryFilter`, which returns it as `500 Internal Server Error` with `source.pointer` set to `request.originalUrl` (the standard `SentryFilter` error shape described above), not the `200`-with-error-envelope quirk used by the Vehicle-Trim publish endpoint.
- **Behavior**: With `id` → verifies the row exists, clears `draftVehicleData`, sets `lastPublishedAt`/`updatedAt`, `reviewStatus: PUBLISHED`, writes submitted fields. Without `id` → rejects duplicate `slug` for the partner, otherwise creates directly as `PUBLISHED` and reorders the partner's vehicle list. Either way, cache is reset and the fresh vehicle (via `getVehicleById`, reading back through the just-reset cache) is returned.

### `POST /v1/vehicle/admin/vehicle/sort-order`
- **Auth**: `ClerkAuthGuard` + `PartnerGuard`.
- **Summary**: Bulk-set `sortOrder` for a set of vehicles.
- **Body** (`updateVehicleSortOrderSchema` = `z.array(...)`, and **this one *is* validated via `@ValidatedBody`**, unlike Vehicle-Trim's sort-order endpoint which uses raw `@Body()`):
```json
[
  { "id": "9a11...-vehicle-uuid-1", "sortOrder": 0 },
  { "id": "9a11...-vehicle-uuid-2", "sortOrder": 1 }
]
```
- **Behavior**: Same bulk-SQL-update approach as Vehicle-Trim's sort-order endpoint (single `UPDATE vehicles ... FROM (VALUES ...)`, replacing a formerly slower per-row transaction loop per the source comments), then resets the cache.
- **Response**: `{ "data": true }`
