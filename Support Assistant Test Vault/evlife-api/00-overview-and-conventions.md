---
tags:
  - overview
---

# EV Life API — Overview & Conventions

This is the reference index for the EV Life Incentive Calculator API (`evlife-api`, a NestJS service). It covers **every** HTTP surface in the codebase: the small partner-facing public API, and the much larger set of internal admin/devops endpoints used to manage vehicles, incentives, locations, and climate data. It also covers the incentives engine — the business logic that powers incentive matching, eligibility, and calculation — which is the core of the product.

This file defines conventions that apply across all other documents in `docs/rag-api/`. Read it first.

## Base URLs

| Environment | URL |
|---|---|
| Production | `https://api.evlifeservices.com` |
| Staging | `https://api-staging.evlifeservices.com` |

## Versioning

The app uses NestJS URI versioning (`VersioningType.URI`), version `1`. Every controller declares `version: '1'` and NestJS prepends `/v1` to the controller's path. So a controller registered at path `api/incentives/incentives-finder-by-trim` is reachable at:

```
POST /v1/api/incentives/incentives-finder-by-trim
```

Full paths documented elsewhere in this doc set already include the `/v1` prefix.

## API surfaces

There are three distinct surfaces in this codebase, distinguished by auth guard and audience:

1. **Public partner API** — `src/api/**`, mounted under `/v1/api/*`. Called by partner integrations (e.g. dealer sites, EV Life's own frontend acting as a "partner"). Protected by `AuthGuard` (partner bearer token). Only 4 of these routes are published in the partner-facing OpenAPI/Redoc docs (see "Public vs internal-but-live routes" below); the rest exist in the same module but are not part of the advertised partner contract.
2. **Admin API** — `src/incentive/admin/**`, `src/vehicle/admin/**`, `src/location/admin/**`, `src/climate/admin/**`. Mounted under paths like `/v1/incentive/admin/*`, `/v1/vehicle/admin/*`, etc. Used by EV Life's internal admin dashboard for CRUD on vehicles, incentives, locations, and climate reference data. Protected by `ClerkAuthGuard` (Clerk session, role-gated).
3. **Devops API** — `src/devops/**`, mounted under `/v1/devops/*`. Operational endpoints that trigger data syncs and cache warming, typically invoked by internal tooling/cron rather than end users. Protected by `ClerkAuthGuard`.

## Public vs internal-but-live routes

Swagger generation (`src/main.ts`) only introspects `ApiModule` (`src/api/**`), and then filters even that down to an allowlist in `src/config/public-api-openapi.ts` (`PUBLIC_API_OPENAPI_PATHS`). As of this writing that allowlist is:

- `POST /v1/api/incentives/incentives-finder-by-trim`
- `POST /v1/api/incentives/incentives-finder-with-climate`
- `POST /v1/api/lookups/trim-with-tco`
- `GET /v1/api/lookups/trim-by-slug/{slug}`

Everything else documented in this doc set — including other routes inside `src/api/**` like `climate-default`, `location-by-zip`, `make-and-trim`, and `partner` — is live and callable but is **not** part of the advertised partner contract and doesn't appear in the public Redoc/Swagger UI at `/docs` or `/api-docs`. Treat those as internal-use routes that happen to share the public API's auth mechanism, not as documented partner features.

## Authentication

### Partner bearer auth (`AuthGuard`, `src/common/guards/auth.guard.ts`)

Used by the public partner API surface. Requires an `Authorization: Bearer <token>` header where `<token>` is a UUID identifying a partner:

- The guard extracts the token, validates it's a well-formed UUID, and looks up a partner record via `AuthService.validatePartnerToken`.
- If the partner doesn't exist or `isEnabled` is false, the request is rejected with `401 Unauthorized`.
- On success, `request.partnerId` is set and available to controllers/services for attributing the request (e.g. `IncentivesFinderByTrimController` reads `request.partnerId` to scope results and track usage).
- Requests to these routes are also passed through `PartnerApiTrackingInterceptor` for partner API usage tracking.

### Clerk auth (`ClerkAuthGuard`, `src/common/guards/clerk-auth.guard.ts`)

Used by admin and devops routes. Requires an `Authorization: Bearer <token>` header, resolved one of three ways:

1. **Admin override key** — if the token exactly matches the `ADMIN_OVERRIDE_KEY` env var, access is granted outright. This exists for Postman/internal tooling use.
2. **Clerk session token** — the token is validated via Clerk (`getAuth(request)`, requires `clerkMiddleware()` to have run upstream in `main.ts`). If there's no authenticated Clerk user, the request is rejected.
3. **Role-gated routes** — some handlers are annotated with a `@Roles(...)` decorator (`src/common/decorators/roles.decorator.ts`, values from `UserRoles` in `src/enums/auth.enum.ts`). If present, the authenticated user's `metadata.roles` (from their Clerk token) must intersect with the required roles or the request is rejected. Routes without `@Roles(...)` just require any authenticated Clerk user.

Guard returns `false` (→ NestJS translates to `403 Forbidden`) rather than throwing, for the failure paths above — this differs from `AuthGuard`, which throws `UnauthorizedException` (`401`).

## Response envelope

Nearly all controllers inject `ResponseService` (`src/common/response/response.service.ts`) and wrap their return value in one of two shapes (`src/common/response/response.interface.ts`):

**Success:**
```json
{ "data": { /* endpoint-specific payload */ } }
```

**Error:**
```json
{
  "errors": [
    { "code": "optional-code", "detail": "human readable detail", "title": "short title", "source": { "pointer": "/some/json/pointer", "parameter": "optional" } }
  ]
}
```

Both are produced via `responseService.successResponse<T>(data)` / `responseService.errorResponse(errors)`. This is a JSON:API-flavored error shape (`source.pointer`, `title`, `detail`).

## Error handling / exception filter

Most controllers are decorated `@UseFilters(SentryFilter)` (`src/common/filters/sentry.filter.ts`). This global-ish per-controller filter:

- Catches all unhandled exceptions, reports them to Sentry, and returns a `ResponseService`-shaped error envelope instead of NestJS's default error body.
- Redacts a fixed list of sensitive fields (e.g. `borrower_personal_id_number`, `borrower_date_of_birth`, `co_borrower_personal_id_number`, `co_borrower_date_of_birth`) recursively from any object it serializes, including circular-reference-safe traversal — this exists because some incentive eligibility flows (e.g. income-based EV incentives) pass borrower PII through the request lifecycle.
- Recognizes two custom error types with special handling: `AtlasError` and `SchemaValidationError` (the latter produced by `ErrorService.formatSchemaError`, which turns Zod `ZodError` issues into human-readable field-path messages, e.g. `"vehicle.trimId: Required"`).

## Request validation

Request bodies are validated with Zod via a custom `@ValidatedBody(schema)` decorator (`src/common/decorators/validate-body.decorator.ts`) rather than NestJS's built-in `ValidationPipe`/class-validator. Schemas are defined alongside DTOs (e.g. `findIncentivesRequestSchema` in `src/api/incentives/incentives-finder.interface.ts`) using `zod`, and the corresponding TypeScript DTO class is generated/annotated via `@anatine/zod-nestjs` (`patchNestjsSwagger()` in `main.ts`) so Swagger can still render accurate schemas from Zod definitions.

## Swagger / interactive docs

The running app serves:

| URL | Description |
|---|---|
| `/docs` | Static Redoc HTML (partner-facing subset only) |
| `/api-docs` | Swagger UI (also scoped to `ApiModule`, filtered to the public allowlist) |
| `/docs-json` | Raw filtered OpenAPI JSON |

None of these three expose the admin or devops surfaces — those are only discoverable by reading the source, which is what the rest of this doc set does.

## Cross-cutting findings & caveats

While generating this doc set, several behaviors surfaced repeatedly across otherwise-unrelated controllers. They're recorded here once instead of being scattered as one-off surprises in each per-module doc (though the relevant module docs also flag them inline where they apply).

### A third, weaker auth pattern: `PartnerGuard`

Beyond `AuthGuard` (partner bearer/UUID) and `ClerkAuthGuard` (Clerk session), some routes use `PartnerGuard`, which only checks that an `x-partner-id` header is *present* — it does not look the partner up in the database or validate the value in any way. Confirmed on the incentive lookups endpoints (`src/incentive/lookups/**`) and `src/location/state/state.controller.ts`; several vehicle admin endpoints also stack it alongside `ClerkAuthGuard`. Don't assume every "protected-looking" route actually authenticates the caller — check which guard is in play.

### HTTP status codes are frequently wrong for the actual error

`SentryFilter` only maps two error types to their "correct" status: Zod-driven `SchemaValidationError` → `400`. Everything else — including NestJS's own `NotFoundException`/`ConflictException`, the custom `AtlasError`, and plain `Error` thrown throughout services — falls through to a generic `500`, even when the underlying condition is a normal "not found" or "conflict" case. This shows up across the admin incentives, income-guideline/sniffer-differ, vehicle admin, climate, and location admin surfaces. **Practical implication: don't infer the error semantics from the HTTP status code — read the JSON error body (`errors[].detail`/`title`).** A few endpoints invert this further and return `200` with an error envelope instead of a non-2xx status (e.g. vehicle-trim publish); a couple of "not found" lookups return `{ data: null }` or an empty array rather than any error at all (e.g. admin incentives `get-by-slug`, `change-log` history for an unknown id).

### Known auth/wiring gaps (not by design, as far as the code shows)

- **`PartnerController`** (`src/api/partner/partner.controller.ts`, routes `GET /v1/api/partner` and `GET /v1/api/partner/{domainOrId}`) has no auth guard at all — unauthenticated, unlike every sibling controller in the same module.
- **`GET /v1/incentive/admin/sniffer-differ/excluded`** has no `ClerkAuthGuard` — unauthenticated, unlike every sibling route in that controller group.
- **Four controllers** (`climate-default`, `make-and-trim`, `trim-by-slug`, `trim-with-tco`) write `UseFilters(SentryFilter);` as a bare statement, missing the `@` decorator prefix. This is a no-op — it does not attach the filter. Unhandled exceptions on these four routes fall through to NestJS's default error body instead of the documented `ResponseService` error envelope.

### A possible correctness bug in tiered incentive amounts

`incentives-brain.service.ts:150` (`figureOrCondition`) checks `r.result.type` to decide which rule result to prefer when a leaf OR-condition group has multiple passing rules, but `json-rules-engine`'s `RuleResult.result` is a boolean, not an object with a `type` field. In practice this means the intended "prefer the outcome that changes the incentive amount" logic never triggers, and tiered incentive amounts authored as an OR group resolve by storage/evaluation order rather than by tier logic. See [02-incentives-engine-matching-and-eligibility.md](02-incentives-engine-matching-and-eligibility.md) for detail. This is flagged as an observation from reading the code, not a confirmed bug ticket — worth a closer look if tiered-amount incentives are behaving unexpectedly.

## Document map

See [README.md](README.md) in this directory for the full list of generated documentation files and what each covers.
