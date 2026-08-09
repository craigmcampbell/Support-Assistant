# evlife-api Documentation (RAG source set)

This directory is a complete documentation set for the EV Life Incentive Calculator API (`evlife-api`), written for embedding into a vector store (chromadb) to power a RAG chatbot. It covers every HTTP surface in the codebase — public partner API, internal admin dashboards, and devops sync endpoints — plus a conceptual deep-dive on the incentives engine itself.

Each file is self-contained enough to be a good retrieval unit on its own, but [00-overview-and-conventions.md](00-overview-and-conventions.md) is the shared reference every other file assumes: base URLs, versioning, auth patterns, response envelope, and error handling. Read it first, and see its **Cross-cutting findings & caveats** section for behaviors (auth gaps, inconsistent HTTP status codes) that recur across many endpoints documented elsewhere in this set.

## Files, in reading order

| File | Covers |
|---|---|
| [00-overview-and-conventions.md](00-overview-and-conventions.md) | Base URLs, API versioning, the three auth patterns (`AuthGuard`, `ClerkAuthGuard`, `PartnerGuard`), the `ResponseService` success/error envelope, `SentryFilter` error handling, Zod request validation, and a cross-cutting findings section (auth gaps, status-code inconsistencies, a possible engine bug). |
| [01-public-partner-api.md](01-public-partner-api.md) | `src/api/**` — the partner-facing surface: incentives finder (by trim, with climate), lookups (climate-default, location-by-zip, make-and-trim, trim-by-slug, trim-with-tco), and partner info. Notes which 4 of these 8 routes are in the officially published OpenAPI/Redoc docs vs. live-but-undocumented. |
| [02-incentives-engine-matching-and-eligibility.md](02-incentives-engine-matching-and-eligibility.md) | Conceptual deep-dive: what an "incentive" is as a domain object, and the end-to-end pipeline from vehicle trim + location (+ income/climate context) to a matched, calculated list of incentives — condition-tree evaluation, income guidelines, the rules engine. |
| [03-incentives-engine-lifecycle-and-data-quality.md](03-incentives-engine-lifecycle-and-data-quality.md) | Conceptual deep-dive: the draft → review → publish lifecycle for incentive records (including the "restricted" draft path), change-log auditing, the sniffer-differ system that detects when source government/utility pages change, and cache invalidation on publish. |
| [04-admin-incentives-endpoints.md](04-admin-incentives-endpoints.md) | `src/incentive/admin/incentives/**` — the HTTP surface for the lifecycle described in doc 03: draft, draft-cancel, draft-restricted, publish (+description, +filing-steps), get-by-slug, export, search, change-log, sd-draft-new, delete. |
| [05-admin-income-guideline-sniffer-differ-summary.md](05-admin-income-guideline-sniffer-differ-summary.md) | `src/incentive/admin/income-guideline/**`, `src/incentive/admin/sniffer-differ/**`, `src/incentive/admin/summary/**`, `src/incentive/admin/metrics` — the HTTP surface for income-based eligibility tables, the sniffer-differ system's configuration/queue/excluded/failures, eligibility-criteria summaries, and partner API usage metrics. |
| [06-incentive-lookups-endpoints.md](06-incentive-lookups-endpoints.md) | `src/incentive/lookups/**` — reference/enum-style data: incentive category, product class, source, type, and per-state incentive listings. Uses the `PartnerGuard` auth pattern, not `AuthGuard`/`ClerkAuthGuard`. |
| [07-climate-and-location-admin-endpoints.md](07-climate-and-location-admin-endpoints.md) | `src/climate/admin/**` (job-runner, job, state — electric rate / fuel price data jobs) and `src/location/**` (admin CRUD for air quality districts, cities, counties, utilities, zip codes; plus the separate, more lightly-guarded `location/state` endpoint). |
| [08-vehicle-admin-endpoints.md](08-vehicle-admin-endpoints.md) | `src/vehicle/admin/**` — body type, make, partner, user lookups, plus the parallel vehicle and vehicle-trim draft → review → publish resources (mirrors the incentives lifecycle pattern). |
| [09-devops-endpoints.md](09-devops-endpoints.md) | `src/devops/**` — operational sync/warm endpoints (incentive cache warm, incentive sync, income-guideline sync, vehicle sync, update-rates) typically invoked by internal tooling/cron rather than the admin dashboard. |

## Suggested chunking for embedding

Each `##`/`###` heading within a file marks a natural chunk boundary (one endpoint, or one coherent concept in the engine docs). If your chunker doesn't split on headings, these files are already sized reasonably (200–750 lines) to embed as whole documents per file, with the filename/title providing enough context to disambiguate.
