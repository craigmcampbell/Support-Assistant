# Public Partner API (`src/api/**`)

This document covers the `ApiModule` (`src/api/api.module.ts`) — the controller surface mounted under `/v1/api/*` and protected (in principle — see the Notes below on `PartnerController`) by the partner bearer `AuthGuard`. Its audience is external partner integrations: dealer sites, lead-gen tools, and EV Life's own frontend acting as a "partner" client. All conventions (base URLs, versioning, the response envelope, `SentryFilter` error handling, `@ValidatedBody` Zod validation) are defined in [00-overview-and-conventions.md](00-overview-and-conventions.md) and are applied, not redefined, here.

Only **4** of the 8 controllers registered in `ApiModule` are part of the officially published partner contract (listed in `PUBLIC_API_OPENAPI_PATHS`, `src/config/public-api-openapi.ts`, and rendered at `/docs` and `/api-docs`):

- `POST /v1/api/incentives/incentives-finder-by-trim`
- `POST /v1/api/incentives/incentives-finder-with-climate`
- `POST /v1/api/lookups/trim-with-tco`
- `GET /v1/api/lookups/trim-by-slug/{slug}`

The other 4 controllers in this module — `climate-default`, `location-by-zip`, `make-and-trim`, and `partner` — are live and callable (they share the same `ApiModule`/`AuthGuard` wiring) but are **not** part of the advertised partner contract. Each of those four controllers is also explicitly decorated `@ApiExcludeController()`, which independently keeps them out of Swagger generation even before the path-allowlist filter runs. Each endpoint section below is labeled accordingly.

Every controller in this module is confirmed registered in `src/api/api.module.ts`'s `controllers` array; nothing in `src/api/**` is missing from that list.

---

## 1. `POST /v1/api/incentives/incentives-finder-by-trim`

**Status:** Published public endpoint (in `PUBLIC_API_OPENAPI_PATHS`).
**Auth:** `AuthGuard` (partner bearer token) + `PartnerApiTrackingInterceptor`.
**Summary:** Given a customer's location and household details plus one or more vehicle slugs, returns matched incentives (federal, state, utility, etc.) for each vehicle.

Source: `src/api/incentives/incentives-finder-by-trim/incentives-finder-by-trim.controller.ts`, `.service.ts`; shared schema in `src/api/incentives/incentives-finder.interface.ts`; response types in `src/api/incentives/incentive-engine.interface.ts`.

### Request

Body validated by `findIncentivesRequestSchema` (`@ValidatedBody`).

| Field | Type | Required | Notes |
|---|---|---|---|
| `householdIncome` | `number` | Yes | Annual household income in USD. |
| `householdSize` | `number` | Yes | Number of people in the household. |
| `slugs` | `string[]` | Yes | One or more of your vehicle trim slugs to fetch incentives for. |
| `taxFilingStatus` | `enum TaxFilingStatus` | Yes | One of `"Head of Household"`, `"Married filing Jointly"`, `"Married filing Separately"`, `"Single"`. |
| `utility` | `string` | Yes | Electric utility provider name (e.g. from the `location-by-zip` `electricUtilityOptions` list). |
| `zipCode` | `string` | Yes | Customer ZIP code, used for location-based eligibility. |
| `airQualityDistrict` | `string \| null` | No | Air quality management district name; pass `null` if unknown. |
| `carScrapOrRetire` | `boolean` | No | Whether the customer is scrapping/retiring an existing vehicle. Defaults to `false` in the service. |
| `groupIncentives` | `boolean` | No | If `true`, use the response's `incentivesByType`; if `false`, use `incentives`. Defaults to `true` in the service. |
| `vehicleCondition` | `enum LoanType` | No | One of `"new"`, `"refinance"`, `"used"`, `"lease-buyout"`. Defaults to `"new"` in the service. |

### Example request

```
POST /v1/api/incentives/incentives-finder-by-trim
Authorization: Bearer 3f1c9e2a-9b7d-4a2e-8b8a-1c1f7e2d9a10
Content-Type: application/json

{
  "householdIncome": 75000,
  "householdSize": 3,
  "slugs": ["2024-chevrolet-bolt-euv-lt"],
  "taxFilingStatus": "Single",
  "utility": "Pacific Gas & Electric Co",
  "zipCode": "94105",
  "carScrapOrRetire": false,
  "groupIncentives": true
}
```

### Response

`data` is an array of `IncentiveDetail` (one entry per requested slug):

| Field | Type | Notes |
|---|---|---|
| `vehicleSlug` | `string` | Echoes the vehicle trim slug this entry is for. |
| `deferredIncentivesSum` | `number` | Sum of incentive amounts deferred to a later point (e.g. tax-credit-only incentives). |
| `incentive_sum` | `number` | Total incentive amount (snake_case — inherited as-is from the incentives engine). |
| `prePurchaseVehicleIncentiveSum` | `number` | Sum of incentives applicable before purchase. |
| `vehicleIncentiveSum` | `number` | Sum of vehicle-specific incentives. |
| `incentives` | `IncentiveDisplay[]` (optional) | Flat list of matched incentives. Present when `groupIncentives: false`. |
| `incentivesByType` | `IncentiveByType[]` (optional) | Incentives grouped by type/category (`{ type, category, amount, incentives }`). Present when `groupIncentives: true` (the default). |

`IncentiveDisplay` (each incentive) includes: `id`, `slug`, `title`, `description`, `amount`, `amountDetail`, `incentiveType`, `incentiveCategory`, `incentiveProductClass`, `incentiveSource`, `administratorName`/`administratorURL`/`administratorEmail`/`administratorPhone`/`administratorAddress`, `links` (`{ title, link, sortOrder }[]`), `deadlineInDays`, `deadlineStartsFrom`, `effectiveOn`, `effectiveUntil`, `expirationDate`, `timeToReceive`, `isNonStackable`, `nonStackableGroup`, and `childIncentives` (nested `IncentiveDisplay[]`).

### Example response

```json
{
  "data": [
    {
      "vehicleSlug": "2024-chevrolet-bolt-euv-lt",
      "deferredIncentivesSum": 0,
      "incentive_sum": 9750,
      "prePurchaseVehicleIncentiveSum": 7500,
      "vehicleIncentiveSum": 7500,
      "incentivesByType": [
        {
          "type": "Federal Tax Credit",
          "category": "Vehicle",
          "amount": 7500,
          "incentives": [
            {
              "id": "b6e2b6b0-2f1a-4d3e-9e2a-1f6a2c3d4e5f",
              "slug": "federal-ev-tax-credit",
              "title": "Federal EV Tax Credit",
              "description": "Federal tax credit for qualifying new electric vehicles.",
              "amount": 7500,
              "amountDetail": null,
              "incentiveType": "Tax Credit",
              "incentiveCategory": "Vehicle",
              "incentiveProductClass": "New Vehicle",
              "incentiveSource": "Federal",
              "administratorName": "IRS",
              "administratorURL": "https://www.irs.gov",
              "links": [],
              "deadlineInDays": null,
              "isNonStackable": false,
              "nonStackableGroup": [],
              "childIncentives": []
            }
          ]
        },
        {
          "type": "Utility Rebate",
          "category": "Utility",
          "amount": 2250,
          "incentives": []
        }
      ]
    }
  ]
}
```

### Notable error cases

- **400** — Zod validation failure (e.g. missing `householdIncome`) is surfaced as `SchemaValidationError` by `ErrorService.formatSchemaError`, producing a message like `"householdIncome is required"`.
- **401** — Missing/invalid bearer token, or a disabled partner (`AuthGuard`).
- **500** — Unrecognized ZIP code. `LocationService.getLocationByZipCode` throws `ZipNotFoundError` (a plain `Error`, not `AtlasError`), which `SentryFilter` treats as a generic uncaught exception → `500` with title `"Internal Server Error"`. The first time a partner submits an unknown ZIP, it's recorded in the `InvalidZipCode` table and a Slack alert is sent; repeat lookups of the same bad ZIP increment a counter instead of re-alerting.
- **500** — Unknown vehicle slug also surfaces as a generic `Error` (`VehicleTrimService`/cache lookup), yielding the same `500` shape.

### Notes

- `request.partnerId` (set by `AuthGuard`) scopes both the location lookup and every vehicle-trim lookup — a slug from another partner's catalog will not resolve.
- The controller loops slugs **sequentially** (`for...of`) calling `getVehicleTrimBySlug` once per slug, then calls `incentiveFinderService.findIncentives` once with all vehicles batched together.
- `groupIncentives` genuinely changes response shape — clients must check which of `incentives`/`incentivesByType` is populated rather than assuming one or the other always exists.
- This controller and `incentives-finder-with-climate` share the identical request schema (`findIncentivesRequestSchema`) and nearly identical service logic; the only difference is that this endpoint does not attach climate/TCO data to each result.
- This route is also passed through `PartnerApiTrackingInterceptor`, which records partner API usage (partner ID + endpoint path) for both successful and failed calls.

---

## 2. `POST /v1/api/incentives/incentives-finder-with-climate`

**Status:** Published public endpoint (in `PUBLIC_API_OPENAPI_PATHS`).
**Auth:** `AuthGuard` (partner bearer token) + `PartnerApiTrackingInterceptor`.
**Summary:** Identical to `incentives-finder-by-trim`, but each result also includes a `climateSummary` object (annual emissions/fuel-savings estimates vs. a comparable gas vehicle).

Source: `src/api/incentives/incentives-finder-with-climate/incentives-finder-with-climate.controller.ts`, `.service.ts`. Shares `findIncentivesRequestSchema` from `src/api/incentives/incentives-finder.interface.ts`.

### Request

Identical schema to `incentives-finder-by-trim` above — see that section's request table. Same required fields: `householdIncome`, `householdSize`, `slugs`, `taxFilingStatus`, `utility`, `zipCode`.

### Example request

```
POST /v1/api/incentives/incentives-finder-with-climate
Authorization: Bearer 3f1c9e2a-9b7d-4a2e-8b8a-1c1f7e2d9a10
Content-Type: application/json

{
  "householdIncome": 95000,
  "householdSize": 2,
  "slugs": ["2024-hyundai-ioniq-5-se"],
  "taxFilingStatus": "Married filing Jointly",
  "utility": "Southern California Edison",
  "zipCode": "90210",
  "groupIncentives": false
}
```

### Response

`data` is `IncentiveWithClimateDetail[]` — everything from `IncentiveDetail` (see previous section) plus:

| Field | Type | Notes |
|---|---|---|
| `climateSummary` | `ClimateSummaryResponseDto \| null` | `null` when the vehicle trim has no `kilowattHoursPer100Miles` set, or when `fuelType` doesn't map to a known `VehicleType` (`BEV`/`PHEV`/`HEV`/`ICE`) — the service logs a warning and skips in the latter case. |

`ClimateSummaryResponseDto` (all numbers rounded to 2 decimal places by the service): `annualEmissionsReductionPercentage`, `annualEmissionsSavingsSummary` (string), `annualForestComparison`, `annualGasComparison`, `annualMaintenanceSavings`, `annualMilesComparison`, `annualWasteComparison`, `electricRateCentsPerKwh`, `fuelPricePerGallonCents`, `monthlyEmissionsSavings`, `totalAnnualEmissionsReductionPercentage`, and `fuelSavings: { monthlyEvFuelCost, monthlyEvFuelSavings, monthlyIceFuelCost }`.

### Example response

```json
{
  "data": [
    {
      "vehicleSlug": "2024-hyundai-ioniq-5-se",
      "deferredIncentivesSum": 0,
      "incentive_sum": 7500,
      "prePurchaseVehicleIncentiveSum": 7500,
      "vehicleIncentiveSum": 7500,
      "incentives": [
        {
          "id": "b6e2b6b0-2f1a-4d3e-9e2a-1f6a2c3d4e5f",
          "slug": "federal-ev-tax-credit",
          "title": "Federal EV Tax Credit",
          "amount": 7500,
          "incentiveType": "Tax Credit",
          "incentiveCategory": "Vehicle",
          "links": [],
          "nonStackableGroup": [],
          "childIncentives": []
        }
      ],
      "climateSummary": {
        "annualEmissionsReductionPercentage": 62.4,
        "annualEmissionsSavingsSummary": "Equivalent to planting 14 trees",
        "annualForestComparison": 14.2,
        "annualGasComparison": 412.5,
        "annualMaintenanceSavings": 320.0,
        "annualMilesComparison": 12000,
        "annualWasteComparison": 3.1,
        "electricRateCentsPerKwh": 22.5,
        "fuelPricePerGallonCents": 489.0,
        "monthlyEmissionsSavings": 45.2,
        "totalAnnualEmissionsReductionPercentage": 78.1,
        "fuelSavings": {
          "monthlyEvFuelCost": 45.32,
          "monthlyEvFuelSavings": 78.15,
          "monthlyIceFuelCost": 123.47
        }
      }
    }
  ]
}
```

### Notable error cases

Same as `incentives-finder-by-trim`: `400` on schema validation failure, `401` on bad/disabled partner token, `500` (generic, via `SentryFilter`'s fallback branch) on unknown ZIP (`ZipNotFoundError`) or unknown vehicle slug.

### Notes

- Vehicle trims are fetched **in parallel** here (`Promise.all(slugs.map(...))`), unlike `incentives-finder-by-trim`'s sequential loop — a minor implementation difference between the two otherwise-parallel endpoints.
- `getClimateSummary` uses `DEFAULT_ANNUAL_MILES_DRIVEN` (`src/climate/climate.constants.ts`) — the same default exposed via `GET /v1/api/lookups/climate-default` — there's no way to override annual mileage on this endpoint; use `POST /v1/api/lookups/trim-with-tco` if you need a custom mileage/rate assumption.
- For PHEVs, `phevElectricRange` and `phevHybridEfficiencyMpg` are derived from the vehicle trim's own `electricRangeInMilesEpa`/`mpg` and passed into the climate calculation automatically; the caller does not supply these.

---

## 3. `GET /v1/api/lookups/climate-default`

**Status:** Live but undocumented (internal-use) — `@ApiExcludeController()`, not in `PUBLIC_API_OPENAPI_PATHS`.
**Auth:** `AuthGuard` (partner bearer token). No `PartnerApiTrackingInterceptor` on this controller.
**Summary:** Returns the two default assumptions (gas car efficiency, annual mileage) used elsewhere in the API when a caller doesn't supply their own.

Source: `src/api/lookups/climate-default/climate-default.controller.ts`. No request body/params; no dedicated service (logic is inline in the controller, sourced from `src/climate/climate.constants.ts`).

### Request

No path params, query params, or body.

```
GET /v1/api/lookups/climate-default
Authorization: Bearer 3f1c9e2a-9b7d-4a2e-8b8a-1c1f7e2d9a10
```

### Response

`data`: `ClimateDefaultResponseDto`

| Field | Type | Notes |
|---|---|---|
| `gasCarEfficiency` | `number` | `DEFAULT_GAS_CAR_EFFICIENCY` constant — assumed MPG for a comparison gas vehicle. |
| `annualMileage` | `number` | `DEFAULT_ANNUAL_MILES_DRIVEN` constant — assumed annual miles driven. |

### Example response

```json
{
  "data": {
    "gasCarEfficiency": 25,
    "annualMileage": 12000
  }
}
```

### Notable error cases

- **401** — Missing/invalid/disabled partner token.
- No other failure modes; this handler does no I/O and cannot itself throw.

### Notes

- **`SentryFilter` is not actually applied here.** The source reads `UseFilters(SentryFilter);` with no `@` decorator prefix — it's a bare function call whose return value is discarded, not a class decorator. In practice this handler has no failure paths so it's moot for this endpoint, but it means any future exception here would fall through to NestJS's default exception handling (a raw Nest error body) instead of the `ResponseService` error envelope described in the overview doc. The same pattern (missing `@`) recurs on `make-and-trim`, `trim-by-slug`, and `trim-with-tco` — see their Notes sections.
- These constants are the same ones implicitly used by `incentives-finder-with-climate`'s climate summary calculation (annual mileage) — this endpoint exists so a partner UI can display/pre-fill the assumptions being used.

---

## 4. `GET /v1/api/lookups/location-by-zip/{zipCode}`

**Status:** Live but undocumented (internal-use) — `@ApiExcludeController()`, not in `PUBLIC_API_OPENAPI_PATHS`.
**Auth:** `AuthGuard` (partner bearer token).
**Summary:** Resolves a ZIP code to city/county/state, default utility/air-quality-district, current fuel/electric rates, and the full list of utility and air-quality-district options for that state.

Source: `src/api/lookups/location-by-zip/location-by-zip.controller.ts`; logic delegates to `LocationService.getLocationByZipCode` (`src/location/location.service.ts`).

### Request

| Param | Location | Type | Required | Constraints |
|---|---|---|---|---|
| `zipCode` | path | `string` | Yes | Must be exactly 5 characters (`getLocationByZipCodeSchema`: `z.string().length(5)`). |
| `source` | query | `string` (`InvalidZipCodeSource` enum) | No | One of `IP`, `QS`, `UNKNOWN`, `USER`. Defaults to `UNKNOWN` if omitted. Used only to tag how an *invalid* ZIP lookup was sourced, for internal tracking. |

Validation here is unusual for this module: the controller doesn't use `@ValidatedBody` (there's no body) — it manually calls `getLocationByZipCodeSchema.parse({ zipCode, source })` inline before invoking the service.

### Example request

```
GET /v1/api/lookups/location-by-zip/94105?source=USER
Authorization: Bearer 3f1c9e2a-9b7d-4a2e-8b8a-1c1f7e2d9a10
```

### Response

`data`: `GetLocationResponseDto`

| Field | Type | Notes |
|---|---|---|
| `city` | `string` | |
| `county` | `string` | |
| `state` | `string` | State code (e.g. `"CA"`). |
| `stateId` | `number` | Internal state ID — useful as input to `trim-with-tco`'s `stateId` field. |
| `zipCode` | `string` | Echoes the input ZIP. |
| `latitude` / `longitude` | `number \| null` | |
| `defaultAirQualityDistrict` | `string \| null` | |
| `defaultElectricUtility` | `string \| null` | |
| `airQualityDistrictOptions` | `string[]` | All AQD names for the ZIP's state, alphabetically sorted. |
| `electricUtilityOptions` | `string[]` | All utility names for the ZIP's state, alphabetically sorted. |
| `electricRateCentsPerKwh` | `number` | Current state electric rate. |
| `fuelPricePerGallonCents` | `number` | Current state gas price. |

### Example response

```json
{
  "data": {
    "city": "San Francisco",
    "county": "San Francisco",
    "state": "CA",
    "stateId": 5,
    "zipCode": "94105",
    "latitude": 37.7898,
    "longitude": -122.3942,
    "defaultAirQualityDistrict": "Bay Area AQMD",
    "defaultElectricUtility": "Pacific Gas & Electric Co",
    "airQualityDistrictOptions": ["Bay Area AQMD", "Sacramento Metro AQMD"],
    "electricUtilityOptions": ["Pacific Gas & Electric Co", "Southern California Edison"],
    "electricRateCentsPerKwh": 27.4,
    "fuelPricePerGallonCents": 489.0
  }
}
```

### Notable error cases

- **400** — `zipCode` not exactly 5 characters (Zod `.length(5)` failure) → `SchemaValidationError`.
- **401** — Missing/invalid/disabled partner token.
- **500** — Unrecognized ZIP (`ZipNotFoundError`, a plain `Error`) → generic `500` "Internal Server Error" via `SentryFilter`'s fallback branch (same caveat as the incentives-finder endpoints).

### Notes

- **`SentryFilter` *is* correctly applied here** (`@UseFilters(SentryFilter)` with the `@`), unlike its sibling lookup controllers — see Notes on `climate-default` above for the pattern that's broken elsewhere.
- The first time a given partner looks up an unrecognized ZIP, the API records it in the `InvalidZipCode` table (tagged with the supplied/defaulted `source`) and fires a Slack alert to the `invalidZipcodes` channel; subsequent lookups of the same bad ZIP by the same partner just increment a counter rather than re-alerting.
- This is effectively the "reference data" endpoint that `incentives-finder-by-trim`/`-with-climate` call internally (via `LocationService`) to resolve `zipCode` into `city`/`county`/`state`/lat-long before running incentive matching — calling it directly lets a partner UI pre-populate a utility/AQD picker before submitting an incentives-finder request.

---

## 5. `GET /v1/api/lookups/make-and-trim`

**Status:** Live but undocumented (internal-use) — `@ApiExcludeController()`, not in `PUBLIC_API_OPENAPI_PATHS`.
**Auth:** `AuthGuard` (partner bearer token).
**Summary:** Returns the partner's full vehicle catalog (makes/models and their trims) as configured in EV Life's system.

Source: `src/api/lookups/make-and-trim/make-and-trim.controller.ts`; delegates to `VehicleService.getVehiclesByPartnerId` (`src/vehicle/vehicle.service.ts`).

### Request

| Param | Location | Type | Required | Notes |
|---|---|---|---|---|
| `draftPreview` | query | `string` (`"true"`/`"false"`) | No | Not Zod-validated — read as a raw string and compared `=== 'true'`. Any other value (including omission) is treated as `false`. When `true`, returns vehicles/trims including unpublished draft data instead of only published/`DRAFT_EDIT` records. |

### Example request

```
GET /v1/api/lookups/make-and-trim
Authorization: Bearer 3f1c9e2a-9b7d-4a2e-8b8a-1c1f7e2d9a10
```

### Response

`data`: `VehicleDto[]`

| Field | Type | Notes |
|---|---|---|
| `id` | `string` | |
| `make` | `string` | |
| `makeId` | `number` | |
| `name` | `string` | Model name. |
| `slug` | `string` | |
| `year` | `number \| undefined` | |
| `bodyType` / `bodyTypeId` | `string \| undefined` / `number \| undefined` | |
| `fuelType` | `string \| undefined` | |
| `manufacturerUrl` | `string \| undefined` | |
| `reviewStatus` | `ReviewStatus \| undefined` | Prisma enum (e.g. `PUBLISHED`, `DRAFT_EDIT`, `DRAFT_NEW`). |
| `partnerId` / `partner_id` | `string` | Duplicated under both a camelCase and snake_case key. |
| `createdAt` / `updatedAt` / `lastPublishedAt` | `Date` | |
| `vehicleTrims` | `VehicleTrimDto[]` | Each trim: `id`, `trimName`, `trimSlug`, `year`, `msrp`, `baseModelMsrp`, `batterySizeKwh`, `electricRangeInMilesEpa`, `mpg`, `mpgE`, `seats`, `image`, `assembledInNorthAmerica`, `awdFwd`, `connectionTypes`, `federalBatteryComponentPercent`, `federalBatteryMineralPercent`, `grossVehicleWeightRating`, `kilowattHoursPer100Miles`, `isPopularModel`, `popularSortOrder`, `sortOrder`, `thirdRow`, `totalRangeInMiles`, `truecarLink`, `reviewStatus`, `vehicleId`. |

### Example response

```json
{
  "data": [
    {
      "id": "8f2a1e30-1c2d-4e3f-9a1b-2c3d4e5f6a7b",
      "make": "Chevrolet",
      "makeId": 12,
      "name": "Bolt EUV",
      "slug": "chevrolet-bolt-euv",
      "year": 2024,
      "bodyType": "SUV",
      "fuelType": "BEV",
      "reviewStatus": "PUBLISHED",
      "partnerId": "9c1b2a3d-4e5f-6a7b-8c9d-0e1f2a3b4c5d",
      "partner_id": "9c1b2a3d-4e5f-6a7b-8c9d-0e1f2a3b4c5d",
      "vehicleTrims": [
        {
          "id": "1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d",
          "trimName": "LT",
          "trimSlug": "2024-chevrolet-bolt-euv-lt",
          "year": 2024,
          "msrp": 28795,
          "baseModelMsrp": 28795,
          "batterySizeKwh": 65,
          "electricRangeInMilesEpa": 247,
          "mpgE": 115,
          "isPopularModel": true,
          "reviewStatus": "PUBLISHED"
        }
      ]
    }
  ]
}
```

### Notable error cases

- **401** — Missing/invalid/disabled partner token.
- No explicit validation errors; malformed `draftPreview` values silently degrade to `false` rather than erroring.

### Notes

- **`SentryFilter` is not actually applied here** — same `UseFilters(SentryFilter);` missing-`@` issue as `climate-default` (see its Notes section).
- `getVehiclesByPartnerId` (non-draft path) filters to `ReviewStatus.PUBLISHED` and `ReviewStatus.DRAFT_EDIT` records only and is served from `VehicleCacheService`'s in-memory cache (`getVehiclesAndTrims()`); the `draftPreview: true` path bypasses the cache and hits the DB directly via `getVehiclesAndTrimsUsingDraftData`.
- The `slugs` you pass to `incentives-finder-by-trim`/`-with-climate` and the `slug` you pass to `trim-by-slug`/`trim-with-tco` come from this endpoint's `vehicleTrims[].trimSlug`, not the top-level `vehicleTrims[].id` or the vehicle's own `slug`.

---

## 6. `GET /v1/api/lookups/trim-by-slug/{slug}`

**Status:** Published public endpoint (in `PUBLIC_API_OPENAPI_PATHS`).
**Auth:** `AuthGuard` (partner bearer token).
**Summary:** Returns basic identifying details for a single vehicle trim by its slug.

Source: `src/api/lookups/trim-by-slug/trim-by-slug.controller.ts`; delegates to `VehicleTrimService.getVehicleTrimBySlug`.

### Request

| Param | Location | Type | Required | Constraints |
|---|---|---|---|---|
| `slug` | path | `string` | Yes | Not Zod-validated; the controller manually rejects empty string, the literal `"null"`, or the literal `"undefined"` with a `400 BadRequestException`. |
| `draftPreview` | query | `string` (`"true"`/`"false"`) | No | Same semantics as `make-and-trim`'s `draftPreview` — raw string compared to `'true'`; anything else (including omission) is `false`. |

### Example request

```
GET /v1/api/lookups/trim-by-slug/2024-chevrolet-bolt-euv-lt
Authorization: Bearer 3f1c9e2a-9b7d-4a2e-8b8a-1c1f7e2d9a10
```

### Response

`data`: `VehicleTrimBySlugResponseDto`

| Field | Type | Notes |
|---|---|---|
| `bodyType` | `string` | |
| `carMake` | `string` | |
| `fuelType` | `string` | |
| `model` | `string` | |
| `vehicleName` | `string` (optional) | |
| `vehicleSlug` | `string` (optional) | |

Note: the controller's `@ApiResponse` schema annotation additionally lists `vehicleName`/`vehicleSlug` as always-present strings, but the underlying `VehicleTrimBySlugResponseDto` type marks them optional — treat them as possibly absent.

### Example response

```json
{
  "data": {
    "bodyType": "SUV",
    "carMake": "Chevrolet",
    "fuelType": "BEV",
    "model": "Bolt EUV",
    "vehicleName": "Bolt EUV",
    "vehicleSlug": "chevrolet-bolt-euv"
  }
}
```

### Notable error cases

- **400** — `slug` missing, empty, `"null"`, or `"undefined"` → `BadRequestException("Slug is required")`. Because this exception isn't `AtlasError`/`SchemaValidationError`, it still lands in `SentryFilter`'s generic branch, but NestJS's `BadRequestException` carries its own `400` status that Nest applies before the filter's body is written — i.e. status is `400`, but the JSON body is the same `errorResponse` shape used for `500`s (`title: "Internal Server Error"` is *not* set here since NestJS's HTTP layer, not `SentryFilter`'s status default, determines the code).
- **401** — Missing/invalid/disabled partner token.
- **500** — Unknown slug (no matching trim in cache) — generic `Error` from the vehicle cache lookup, `500` "Internal Server Error".

### Notes

- **`SentryFilter` is not actually applied here** — same missing-`@` issue as `climate-default`. Given this controller's `BadRequestException` path, that means a malformed-slug request currently gets whatever body shape NestJS's default exception layer produces rather than the documented `ResponseService` envelope; worth being aware of if you're writing a client that only knows the "envelope" shape.
- `draftPreview: true` uses `formatAndSortVehicleTrimsUsingDraftData`, which pulls in unpublished draft edits for the trim — intended for partner preview tooling, not production traffic.

---

## 7. `POST /v1/api/lookups/trim-with-tco`

**Status:** Published public endpoint (in `PUBLIC_API_OPENAPI_PATHS`).
**Auth:** `AuthGuard` (partner bearer token).
**Summary:** Returns full vehicle trim details plus a total-cost-of-ownership/climate summary, computed from caller-supplied assumptions (annual miles, electricity/gas cost, etc.) rather than EV Life's stored defaults.

Source: `src/api/lookups/trim-with-tco/trim-with-tco.controller.ts`, `trim-with-climate.service.ts`, `trim-with-tco.interface.ts`.

### Request

Body validated by `trimWithClimateRequestSchema` (`@ValidatedBody`):

| Field | Type | Required | Notes |
|---|---|---|---|
| `slug` | `string` | Yes | Your vehicle trim slug (from `make-and-trim`/`trim-by-slug`). |
| `stateId` | `number` | Yes | Numeric state ID (e.g. from `location-by-zip`'s `stateId`). |
| `vehicleType` | `enum VehicleType` | Yes | One of the values in `src/vehicle/enums/vehicle-type.enum.ts` (`BEV`, `PHEV`, `HEV`, `ICE`). |
| `annualMilesDriven` | `number` | Yes | |
| `electricityCostPerKwh` | `number` | Yes | |
| `gasCostPerGallon` | `number` | Yes | |
| `kilowattHoursPer100Miles` | `number` | Yes | Vehicle's energy consumption rate. |
| `gasCarEfficiency` | `number` | No | Assumed comparison gas vehicle MPG; falls back to a service default if omitted. |
| `phevElectricRange` | `number` | No | Only meaningful when `vehicleType` is `PHEV`. |
| `phevHybridEfficiencyMpg` | `number` | No | Only meaningful when `vehicleType` is `PHEV`. |

### Example request

```
POST /v1/api/lookups/trim-with-tco
Authorization: Bearer 3f1c9e2a-9b7d-4a2e-8b8a-1c1f7e2d9a10
Content-Type: application/json

{
  "slug": "2024-chevrolet-bolt-euv-lt",
  "stateId": 5,
  "vehicleType": "BEV",
  "annualMilesDriven": 12000,
  "electricityCostPerKwh": 0.24,
  "gasCostPerGallon": 4.75,
  "kilowattHoursPer100Miles": 28.5
}
```

### Response

`data`: `TrimWithClimateResponseDto`

| Field | Type | Notes |
|---|---|---|
| `id` / `vehicleId` | `string` | Trim ID and parent vehicle ID. |
| `trimSlug` / `vehicleSlug` | `string` | |
| `trimName` / `vehicleName` | `string` | |
| `make` | `string` | |
| `year` | `number` | |
| `bodyType` / `fuelType` | `string` | |
| `image` | `string` | |
| `msrp` / `baseModelMsrp` | `number` | |
| `batterySizeKwh` | `number` | |
| `electricRangeInMilesEpa` | `number` | |
| `mpgE` | `number` | |
| `assembledInNorthAmerica` | `boolean` | |
| `federalBatteryComponentPercent` / `federalBatteryMineralPercent` | `number` | |
| `grossVehicleWeightRating` | `number \| null` | |
| `climateSummary` | `ClimateSummaryResponseDto` | Same shape as in `incentives-finder-with-climate` (see section 2), but **not rounded** here — this service returns the raw `SummaryService.calculateClimateSummary` output directly, unlike the incentives-finder-with-climate service which rounds every numeric field to 2 decimals. |

### Example response

```json
{
  "data": {
    "id": "1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d",
    "vehicleId": "8f2a1e30-1c2d-4e3f-9a1b-2c3d4e5f6a7b",
    "trimSlug": "2024-chevrolet-bolt-euv-lt",
    "vehicleSlug": "chevrolet-bolt-euv",
    "trimName": "LT",
    "vehicleName": "Bolt EUV",
    "make": "Chevrolet",
    "year": 2024,
    "bodyType": "SUV",
    "fuelType": "BEV",
    "image": "https://cdn.evlifeservices.com/vehicles/bolt-euv.png",
    "msrp": 28795,
    "baseModelMsrp": 28795,
    "batterySizeKwh": 65,
    "electricRangeInMilesEpa": 247,
    "mpgE": 115,
    "assembledInNorthAmerica": true,
    "federalBatteryComponentPercent": 100,
    "federalBatteryMineralPercent": 100,
    "grossVehicleWeightRating": null,
    "climateSummary": {
      "annualEmissionsReductionPercentage": 62.418273,
      "annualEmissionsSavingsSummary": "Equivalent to planting 14 trees",
      "annualForestComparison": 14.203,
      "annualGasComparison": 412.51,
      "annualMaintenanceSavings": 320.0,
      "annualMilesComparison": 12000,
      "annualWasteComparison": 3.114,
      "electricRateCentsPerKwh": 24.0,
      "fuelPricePerGallonCents": 475.0,
      "monthlyEmissionsSavings": 45.219,
      "totalAnnualEmissionsReductionPercentage": 78.09,
      "fuelSavings": {
        "monthlyEvFuelCost": 45.32,
        "monthlyEvFuelSavings": 78.15,
        "monthlyIceFuelCost": 123.47
      }
    }
  }
}
```

### Notable error cases

- **400** — Zod validation failure (e.g. missing `kilowattHoursPer100Miles`) → `SchemaValidationError`.
- **401** — Missing/invalid/disabled partner token.
- **500** — Unknown `slug` → generic `Error` from the vehicle-trim cache lookup, `500` "Internal Server Error".

### Notes

- **`SentryFilter` is not actually applied here** — same missing-`@` issue as `climate-default`.
- This is the endpoint to use when a partner wants to let end users override EV Life's default annual-mileage/rate assumptions (compare to `incentives-finder-with-climate`, which always uses `DEFAULT_ANNUAL_MILES_DRIVEN` and the state's stored rates with no override).
- Despite the controller/module naming this "Trim with TCO," the response contains no separate total-cost-of-ownership dollar figure — the payload is vehicle trim details plus the same climate/fuel-savings summary shape used elsewhere, not a distinct TCO calculation.

---

## 8. `GET /v1/api/partner` and `GET /v1/api/partner/{domainOrId}`

**Status:** Live but undocumented (internal-use) — `@ApiExcludeController()`, not in `PUBLIC_API_OPENAPI_PATHS`.
**Auth:** **None.** Unlike every other controller in this module, `PartnerController` has no `@UseGuards(AuthGuard)` and no `@ApiBearerAuth()`. There is also no global `AuthGuard`/`APP_GUARD` configured anywhere in `app.module.ts`/`main.ts` that would apply it implicitly. These two routes are effectively open/unauthenticated despite living in the partner-guarded `ApiModule`.
**Summary:** Looks up partner metadata (name, domain, branding, enabled status) either by partner ID/domain, or lists every partner.

Source: `src/api/partner/partner.controller.ts`; delegates to `PartnerService` (`src/vehicle/partner/partner.service.ts`).

### Request — `GET /v1/api/partner/{domainOrId}`

| Param | Location | Type | Required | Notes |
|---|---|---|---|---|
| `domainOrId` | path | `string` | Yes | If it parses as a UUID, looked up by partner `id`; otherwise looked up by `domain` (exact match). |

### Request — `GET /v1/api/partner`

No params — returns every partner in the system.

### Example requests

```
GET /v1/api/partner/9c1b2a3d-4e5f-6a7b-8c9d-0e1f2a3b4c5d
```
```
GET /v1/api/partner/evlifeservices.com
```
```
GET /v1/api/partner
```

### Response

`data`: `PartnerWithoutTokenDto` (single object for `/{domainOrId}`) or `PartnerWithoutTokenDto[]` (array for the bare route). The partner's bearer `token` field is always stripped server-side (`PartnerService.stripToken`) before either response is built — it is never returned by this endpoint, only by the internal admin partner endpoints.

| Field | Type | Notes |
|---|---|---|
| `id` | `string` (uuid) | |
| `name` | `string` | |
| `domain` | `string \| null` | |
| `isEnabled` | `boolean` | |
| `logo` | `string \| null` | |
| `siteTitle` | `string` | |
| `makeId` | `number \| null` | |

### Example response

```json
{
  "data": {
    "id": "9c1b2a3d-4e5f-6a7b-8c9d-0e1f2a3b4c5d",
    "name": "EV Life Demo Partner",
    "domain": "evlifeservices.com",
    "isEnabled": true,
    "logo": "https://cdn.evlifeservices.com/partners/evlife-demo/logo.png",
    "siteTitle": "EV Life Incentive Finder",
    "makeId": null
  }
}
```

### Notable error cases

- **500** — Unknown `domainOrId` (no matching partner) → `PartnerService` throws a plain `Error("Partner with domainOrId ... not found")` / `Error("Partner with id ... not found")`, caught by `SentryFilter`'s generic branch → `500` "Internal Server Error". There is no `404` here even though "not found" is the actual condition.
- No `401`/`403` — see the Auth note above; these routes accept unauthenticated requests.

### Notes

- **No `AuthGuard` at all** — this is the most significant deviation from the rest of the module. Anyone who can reach the API (no bearer token needed) can enumerate every partner via `GET /v1/api/partner`, including disabled ones, or resolve a partner's internal UUID from its public domain. The response never includes the partner's `token`, so this doesn't leak bearer credentials, but it does leak the full partner roster (names, domains, enabled/disabled status, branding) with no authentication.
- `SentryFilter` *is* correctly applied here (`@UseFilters(SentryFilter)` with the `@`) — this controller doesn't have the missing-`@` bug seen on `climate-default`/`make-and-trim`/`trim-by-slug`/`trim-with-tco`.
- `PartnerApiTrackingInterceptor` (used by the two incentives-finder controllers) reads `request.partnerId` set by `AuthGuard`, or falls back to an `x-partner-id` header (`PartnerIdHeader` constant, `src/api/lookups/lookups.constants.ts`) if present — but that interceptor isn't applied to this controller either, so calls here aren't tracked in partner API usage stats regardless.
- `PartnerService.getPartnerByDomainOrId`/`getPartnerById`/`getAllPartners` all support an `includeToken` parameter, but this controller never passes `true` — the token-including code paths are only reachable from the internal admin surface.
