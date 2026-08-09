# Incentives Engine — Content Lifecycle & Data Quality

This document explains the **editorial and data-quality machinery** behind the incentives engine: how an incentive record moves from draft to live, how every change is diffed and audited, how the system watches external government/utility program pages for changes ("sniffer-differ"), and how the published-data cache is kept in sync.

This is a conceptual/architectural document about *why* and *how the pieces fit together*. The HTTP endpoints that expose these mechanics (`/v1/incentive/admin/incentives/*`, `/v1/incentive/admin/sniffer-differ/*`) are documented separately — see the admin API document. Read [00-overview-and-conventions.md](00-overview-and-conventions.md) first for auth, response envelope, and versioning conventions.

**Related but out of scope here:** the eligibility/matching/calculation logic (the "brain") lives in `src/incentive/incentives-engine/**` and `src/incentive/incentives-finder/**` and is covered in its own document. This document covers everything that gets *data into* those services correctly.

---

## 1. Why this machinery exists

An incentive record in this system is not a simple CRUD row. It is a structured representation of a real-world government or utility program — dollar amounts, income caps, vehicle eligibility rules, filing instructions, expiration dates — and the source of truth for all of it is a **web page owned by someone else** (a state energy office, an air quality management district, a municipal utility). Those pages change without notice: a rebate amount drops, a program goes waitlisted, an income cap is revised, a program expires.

Two consequences drive the design:

1. **Nothing should go live unreviewed.** Edits are staged on the record itself as a *draft*, diffed field-by-field against the currently-live values, reviewed by a human, and then explicitly published. Every step writes an audit-log row naming the actor.
2. **Drift must be detected, not discovered.** An external worker (the "sniffer-differ") periodically fetches the source pages for every monitored incentive, compares what it finds to what the API currently has, and — where it finds a difference — writes a draft back through the same review pipeline a human editor would use. It never writes directly to the live record.

---

## 2. The data model at a glance

Everything below hangs off the `Incentive` model (`prisma/schemas/incentive.prisma`, table `incentives`). The fields that matter for lifecycle:

| Column | Purpose |
|---|---|
| `reviewStatus` (`ReviewStatus` enum) | Lifecycle state of the record. |
| `draftIncentiveData` (`Json?`) | The **staged draft payload** — a JSON blob holding the proposed new state. `null`/`JsonNull` when there is no open draft. |
| `isPublished` (`Boolean`) | Editorial "should this be visible" flag — *distinct from* `reviewStatus`. Part of what the finder's active-incentive filter checks. |
| `isDeleted` (`Boolean`) | Soft-delete tombstone. |
| `isWaitlisted` (`Boolean`) | Program is live but currently waitlisted (funds exhausted etc.). |
| `includeInSnifferDiffer` (`Boolean`, default `true`) | Whether this incentive participates in automated source-page monitoring. |
| `sendRedisMessageOnPublish` (`Boolean`, default `true`) | Control flag: suppresses the post-publish background enqueues for one publish. Always reset to `true` inside the publish transaction. |
| `effectiveOn` / `effectiveUntil` / `expirationDate` | Date windows used by the active-incentive filter. |

`ReviewStatus` (defined in `prisma/schemas/schema.prisma`, shared with the vehicle domain) has five members: `DRAFT_NEW`, `DRAFT_EDIT`, `PUBLISHED`, `REVIEW`, `DELETED`. **Only the first three are used by the incentive flows** — `REVIEW` appears unused anywhere in `src/`, and `DELETED` is only used by `src/vehicle/**`. Incentive soft-delete sets `isDeleted` and leaves `reviewStatus` alone.

**Sub-tables** that a publish rewrites (these are the "subtables" the code names explicitly):

- `IncentiveLink` (`links`) — source URLs, each with `enabledForSnifferDiffer` and `displayOnFrontEnd` flags
- `IncentiveFilingStep` (`filingSteps`) — the how-to-claim instructions
- `childIncentives` — parent/child incentive relationships, stored as `parentIncentiveId` on the child
- `NonStackableIncentiveGroup` + members — mutual-exclusion groups
- `IncentiveConditionGrouping` / `IncentiveCondition` — the eligibility criteria tree

**Side tables** that hang off an incentive:

- `IncentiveChangeLog` — the audit trail (§5)
- `SnifferDifferConfiguration` — per-incentive scrape config, 1:1 (§6.2)
- `SnifferDifferFailure` — per-incentive failure records (§6.5)
- `IncentiveSummary` — LLM-generated eligibility-criteria summary plus `highestValue`/`lowestValue` (§7)

---

## 3. The draft → review → publish lifecycle

### 3.1 The core idea: a draft is a JSON overlay on the live row

There is no separate "draft incentives" table. A draft is the `draftIncentiveData` JSONB column *on the live row itself*, holding a full proposed payload. The live columns and relations keep serving production traffic untouched while a draft is open.

Reading a record for editing (`IncentiveDraftService.getIncentiveWithDraftData`) reconstructs the editing view by **spreading the draft blob over the DB snapshot**:

```
transformToResponseFormat(incentive, conditionGroupingTree)   // live DB state
  ⟵ overlaid by ⟶
incentive.draftIncentiveData                                   // staged changes
  = { ...response, ...draftData, isDraft }
```

`transformToResponseFormat` and `getDraftIncludes` (both in `src/incentive/incentive-draft/incentive-draft.interface.ts`) are the shared normalizers: they flatten Prisma relations into the flat DTO shape (`links[]`, `filingSteps[]` with `sortOrder` mapped from `stepOrder`, `childIncentiveIds[]`, `nonStackableIncentiveIds[]`, `eligibilityCriteria.conditionGrouping`) that both the draft blob and the diff engine speak. Because both sides use the same shape, diffing is a straightforward field-by-field comparison.

`isDraft` is a derived convenience flag, computed as `reviewStatus === DRAFT_NEW || reviewStatus === DRAFT_EDIT` — it is not a stored column.

### 3.2 The three ways a draft begins

All three live in `src/incentive/incentive-draft/incentive-draft.service.ts`.

**(a) A brand-new incentive, created by a human — `createDraftWithNewIncentive`**
Creates the `Incentive` row immediately with `reviewStatus = DRAFT_NEW` and `isPublished = false`, stashes the full submitted payload into `draftIncentiveData`, creates a default `SnifferDifferConfiguration`, and logs a `DRAFT_CREATED` event whose `changes` are computed in "creation mode" (every non-empty field rendered as `Not specified → value`).

Note the asymmetry: the row exists in Postgres from the moment the draft is created, but with `isPublished = false` it fails the active-incentive filter, so the finder never returns it.

**(b) A brand-new incentive, seeded for the sniffer-differ — `createDraftWithNewIncentiveForSnifferDiffer`**
Backs the `sd-draft-new` admin endpoint. This is the "I know a program exists, here are its URLs, go extract it for me" path. It takes a minimal payload (`slug`, `stateId`, `title`, `links[]`, optional `cookieKeyValues` and `customInstructions`), fills in **placeholder defaults** for the required lookups — `PREPURCHASE` category, `VEHICLE` product class, `STATE` source, `REBATE` type — creates the row and its links, creates a `SnifferDifferConfiguration` carrying the supplied cookies/instructions, creates an empty `IncentiveSummary`, logs `DRAFT_CREATED`, and then **enqueues a `NewIncentive` job** to the sniffer-differ queue (§6.3) so the external worker can scrape the URLs and fill in the real content.

> Note an apparent inconsistency here: the parsed `newIncentive` payload stored into `draftIncentiveData` sets `isPublished: false`, but the Prisma `create` writes `isPublished: true` to the column. This appears to make the not-yet-populated record satisfy the active-incentive filter's `isPublished` check while it is still `DRAFT_NEW`. Whether that is deliberate (so the record shows up in downstream tooling) or an oversight is not stated in the code. The draft blob's `isPublished: false` would be applied to the column on the first publish.

**(c) Editing an already-published incentive — `createOrReplaceDraftForIncentive`**
This is where the "staging copy" semantics matter most. The service branches on the current `reviewStatus`:

- `PUBLISHED` → **first edit.** The "previous" state for diffing is read fresh from the DB columns/relations (`transformToResponseFormat`), the new payload is written to `draftIncentiveData`, `reviewStatus` flips to `DRAFT_EDIT`, and the event is logged as `DRAFT_CREATED` (a new draft cycle has begun).
- `DRAFT_EDIT` → **subsequent edit.** The "previous" state is the *existing draft blob*, so the log records draft-to-draft deltas rather than draft-vs-live. Event type is `DRAFT_UPDATED`. If the diff comes back empty, the method returns early and writes **no** change-log row — repeated no-op saves don't pollute the audit trail.
- `DRAFT_NEW` → the incentive isn't live yet, so there's nothing to protect. `updateDraftData` writes the scalar columns **and** the `links` relation directly (delete-all + recreate) in addition to updating the draft blob. This is the one edit path that mutates live columns before publish.

### 3.3 Restricted drafts

`src/incentive/incentive-draft-restricted/incentive-draft-restricted.service.ts` implements a **narrower-authority draft writer**. Structurally it does the same job as `createOrReplaceDraftForIncentive`, but a large set of fields is *locked*: whatever the caller sends for them is discarded and replaced with the current DB values.

The locked set (sourced fresh from `transformToResponseFormat(incentive)`, explicitly "never from `draftIncentiveData`"):

`eligibilityCriteria`, `amount`, `amountDetail`, `title`, `slug`, `childIncentiveIds`, `nonStackableIncentiveIds`, `links`, `stateId`, and (conditionally) `description` and `filingSteps`.

`description` and `filingSteps` are *semi*-locked: the caller's value wins if supplied (`description !== undefined`; `filingSteps` non-empty), otherwise the DB value is kept. So a restricted caller can revise prose and filing instructions but cannot touch money, identity, eligibility rules, or relationships.

Two other differences from the normal draft path:

- **Lookups by name, not id.** The restricted request schema (`draftRestrictedExistingIncentiveSchema`) omits `incentiveCategoryId`/`incentiveProductClassId`/`incentiveSourceId` and instead accepts `incentiveCategory`/`incentiveProductClass`/`incentiveSource` as **strings**, which `resolveLookupIds` maps to numeric ids via the lookup services. If any name fails to resolve, it posts a message to the `snifferDiffer` Slack channel and throws `BadRequestException`. This strongly suggests the intended caller is a non-human client that knows human-readable names rather than internal numeric ids.
- **`sendRedisMessageOnPublish`** is accepted here and written straight to its DB column (explicitly kept out of the JSON blob), letting the caller suppress the post-publish background enqueues for the next publish.

Taken together — name-based lookups, a locked field set centred on prose/filing-steps, Slack alerts on the sniffer-differ channel, and a `SNIFFER_DIFFER` actor type in the audit log — this appears to be **the write-back endpoint the sniffer-differ worker uses** when it detects a change on a source page. It can propose corrections to the human-readable parts of a record and stage them for review, but it cannot silently change a rebate amount or an eligibility rule.

### 3.4 Diffing a draft against live

`src/incentive/incentive-draft-diff/incentive-draft-diff.service.ts` is the single source of truth for "what changed", used both to render the reviewer-facing diff and to populate audit-log rows.

**The field list** is an explicit array (`fieldsToCompare`, ~30 entries) pairing each field name with a *type* that selects a formatter: `string`, `boolean`, `number`, `date`, `lookup`, `links`, `filingSteps`, `incentiveIds`, `eligibilityCriteria`. Diffs compare **rendered display strings**, not raw values, so a change entry is always human-readable:

```json
{ "property": "amount", "currentValue": "2000", "newValue": "1500" }
{ "property": "incentiveCategoryId", "currentValue": "Pre-Purchase", "newValue": "Post-Purchase" }
{ "property": "childIncentiveIds", "currentValue": "None", "newValue": "ca-cvrp, ca-cc4a" }
```

Formatter behaviour worth knowing:
- Booleans render as `Yes`/`No`; `null`/`undefined`/empty-string render as `Not specified`; empty arrays render as `None`.
- `lookup` fields resolve the numeric id to its display name via `IncentiveLookupAggregatorService`.
- `incentiveIds` fields resolve UUIDs to human-readable **slugs**. All ids across both payloads are pre-resolved in one batched `findMany` (`prefetchIncentiveSlugs`) — the comment notes this replaced up to four separate round-trips per diff.
- `filingSteps` render via `formatFilingStepsForChangeLog` (§4).
- `eligibilityCriteria` renders as pretty-printed JSON.
- Dates render `MM/DD/YYYY` in UTC.

**Normalizers prevent false positives.** Before formatting, several field types get a canonical JSON form so cosmetic differences don't register as changes:
- `filingStepsJsonForDiffCompare` — sorts by `sortOrder`/`stepOrder`, trims, keeps only `title`+`description` (so reordering the payload array without changing order values is not a change).
- `linksJsonForDiffCompare` — sorts by `sortOrder`, trims, keeps `link`/`title`/`enabledForSnifferDiffer`.
- `incentiveIdsJsonForDiffCompare` — sorts; ids are treated as a **set**, so ordering is irrelevant.
- `eligibilityJsonForDiffCompare` — recursively strips metadata keys (`id`, `incentiveId`, `groupingId`, `createdAt`, `updatedAt`), sorts object keys and array members, and drops empty branches. This is what makes it possible to tell "the criteria tree actually changed" apart from "the tree was rewritten with new row UUIDs".

**Three entry points:**

| Method | "New" state comes from | Used by |
|---|---|---|
| `getDraftChanges(id)` | persisted `draftIncentiveData` | reviewer-facing diff view |
| `computePersistedDraftDiff(id)` | persisted `draftIncentiveData` | standard draft publish |
| `computeInlineDraftDiff(payload)` | the in-flight request body | "quick publish" (publish payload directly, no stored draft) |
| `computeChangesForLog(prev, next, isCreation)` | explicit pair | draft create/update logging |

When `reviewStatus === DRAFT_NEW`, `calculateDraftChanges` emits **every** field as `Not specified → value` rather than diffing, since there is no meaningful prior state.

**`computeChangedSubtables`** is a separate, cheaper output of the same normalizers: it returns the *set* of sub-table names (`links`, `filingSteps`, `childIncentiveIds`, `nonStackableIncentiveIds`, `eligibilityCriteria`) whose payload does not deep-equal the persisted state. The publish flow uses it to skip work (§3.5). The code comments make the invariant explicit: because both the audit diff and the write-gating use the same normalizers, *a publish that wouldn't produce a change-log entry for a subtable also won't touch that subtable in the DB.*

### 3.5 Publishing (draft → live)

`src/incentive/incentive-publish/incentive-publish.service.ts`. Two entry points:

**`publishDraft(id, actor)` — promote the stored draft.**
1. Load the incentive with the relations needed for sub-table equality (`SUBTABLE_EQUALITY_INCLUDES`).
2. Reject unless `reviewStatus` is `DRAFT_NEW` or `DRAFT_EDIT`; reject if `draftIncentiveData` is absent.
3. Capture `sendRedisMessageOnPublish` **before** the transaction (the transaction always resets it to `true`).
4. **Start the diff before the transaction**, deliberately, so its read observes the pre-publish state — the transaction wipes `draftIncentiveData`. The promise is not awaited here.
5. Compute `changedSubtables`.
6. Run the publish transaction.
7. Fire-and-forget the change-log write (`PUBLISHED`, or `PUBLISHED_NEW` when promoting a `DRAFT_NEW`).
8. Refresh the Redis cache (§8) — this one **is** awaited.
9. Return `{ incentive, sendRedisMessages }`.

**`publishFromDraftData(payload, actor)` — "quick publish".** Takes a complete payload in the request body and publishes it without requiring a stored draft. If the payload has an `id` it takes the existing-incentive path; otherwise it creates and publishes a brand-new incentive in one shot (`createAndPublishNewIncentive`, with all sub-tables treated as changed). New incentives always get the post-publish enqueues; existing ones respect `sendRedisMessageOnPublish`.

**Inside the transaction** (`publishExistingIncentiveFromDraft`, 15 s timeout / 5 s max wait — the comment notes the Prisma default of 5 s was producing "rollback cannot be executed on an expired transaction" errors on large criteria trees):

- Scalars from the draft payload are written onto the row.
- `draftIncentiveData` → `JsonNull`, `reviewStatus` → `PUBLISHED`, `sendRedisMessageOnPublish` → `true`, `updatedAt` → now.
- `processRelatedData` rewrites each sub-table **only if it is in `changedSubtables`**, as a `deleteMany` + `createMany` pair:
  - `links`, `filingSteps` — delete all, recreate from payload.
  - `childIncentiveIds` — null out `parentIncentiveId` on current children, then set it on the new set (self-references filtered out).
  - `nonStackableIncentiveIds` — drop the existing group and its members, create a fresh group (self-references filtered out).
  - `eligibilityCriteria` — `removeExistingCriteria` walks the grouping tree by parent pointer one depth level at a time and bulk-deletes conditions then groupings; `addNewCriteria` re-inserts the tree with **client-generated UUIDs** in breadth-first order so parents precede children within a single `createMany` (Postgres FK checks are immediate and `createMany` preserves row order). Comments note this replaced O(N+M) sequential `create()` calls, and that `removeExistingCriteria` was moved off `IncentiveConditionGroupingService` because that path did a full-table scan against the *non-transactional* Prisma client — both a performance problem and a consistency window.

**Eligibility criteria are treated conservatively.** `computeChangedSubtablesForExisting` passes `eligibilityCriteria: undefined` as the base and then force-adds `'eligibilityCriteria'` to the changed set unless *both* the persisted tree and the payload tree are empty. The stated rationale: loading the existing tree to compare it would cost more than just rewriting it.

### 3.6 Cancelling a draft

`IncentiveDraftService.cancelDraft(id, actor)`:

- `DRAFT_NEW` → the record never existed publicly, so it is **hard-deleted** (§9) and the method returns immediately — no change-log row is written (the log rows would be cascade-deleted anyway).
- Anything else (i.e. `DRAFT_EDIT`) → revert: `reviewStatus` → `PUBLISHED`, `draftIncentiveData` → `JsonNull`, `sendRedisMessageOnPublish` reset to `true`. A `DRAFT_CANCELLED` event is logged with `changes: null`. The live columns and relations were never touched, so nothing else needs undoing — this is the payoff of the overlay design.

### 3.7 Publishing sub-resources directly

Two services bypass the whole draft mechanism to publish a single field, straight to live:

**`IncentivePublishDescriptionService.publishDescription(id, dto, actor)`** — updates `description` only.
**`IncentivePublishFilingStepsService.publishFilingSteps(id, dto, actor)`** — replaces the whole `IncentiveFilingStep` set in a transaction (delete-all + create-all), then re-fetches so callers get the DB-assigned serial ids.

Both share a distinctive guard: **the incentive must be in `PUBLISHED` status.** If it isn't (i.e. a draft is open), they write a `PUBLISHED` change-log row whose `changes` entry *records the failure itself* — e.g. `newValue: "Publish failed: incentive must be in PUBLISHED status, current status is DRAFT_EDIT"` — and then throw `ConflictException`. Recording refused writes in the audit trail appears intended to make it visible when an automated caller repeatedly tries to push content into a record that a human is currently editing.

Both are also idempotent with respect to the audit trail: if the new value equals the old (for filing steps, compared via a trimmed/normalized JSON of `title`/`description`/`sortOrder`), no change-log row is written.

These two exist because the sniffer-differ's run options include `publishDescription` and `publishFilingStep` flags (§6.3) — the worker can be told to write regenerated prose and filing instructions **straight to live**, skipping human review, while all higher-stakes fields still go through the draft pipeline.

---

## 4. Filing steps

**Concept.** Filing steps are the ordered, human-facing "how do I actually claim this?" instructions for an incentive — e.g. *1. Purchase or lease your vehicle → 2. Gather your documents → 3. Submit the online application within 90 days*. Each step is a `title` plus an HTML `description`, ordered by `stepOrder` (`IncentiveFilingStep`, table `incentive_filing_steps`, integer autoincrement PK).

**Naming.** The DB column is `stepOrder`; the DTO field is `sortOrder`. `transformToResponseFormat` maps one to the other, and the formatters accept either — worth knowing when reading diff or publish code.

**Read helper.** `src/incentive/filing-steps/filing-steps.service.ts` exposes `getFilingStepsForIncentives(incentiveIds[])`: one batched `findMany` ordered by `(incentiveId, stepOrder)`, then regrouped into one `{ incentiveId, steps[] }` entry **per requested id, including ids with no steps** (they get an empty array). This is a classic N+1-avoiding batch loader. As of this writing it has no caller in this repo outside module registration, so it appears to be either a leftover or a helper staged for a consumer that isn't wired up yet.

**Display formatting** — `src/incentive/filing-steps/format-filing-steps-for-display.ts`:
- `formatFilingStepsForDisplay(steps)` sorts by `sortOrder ?? stepOrder`, strips HTML tags from descriptions, collapses whitespace, and renders a numbered plain-text block: `1. Title\n   description`, blank-line separated. Missing titles render `(no title)`.
- `formatFilingStepsForChangeLog(steps)` wraps it, returning `"None"` for empty/missing input.

This exists so a filing-steps change in the audit log or reviewer diff reads as a legible before/after list instead of a wall of escaped HTML. Both the diff service and the filing-steps publish service use the same function, so the two surfaces stay consistent.

---

## 5. Change log / audit trail

`src/incentive/incentive-change-log/incentive-change-log.service.ts` is deliberately thin — the interesting work (computing `changes`) happens in the diff service. The service does two things: `logEvent(...)` inserts a row, `getChangeHistory(incentiveId)` returns all rows newest-first.

**Row shape** (`IncentiveChangeLog`, table `incentive_change_logs`, indexed on `[incentiveId, createdAt]`, `onDelete: Cascade` from the incentive):

| Field | Notes |
|---|---|
| `eventType` | `DRAFT_CREATED`, `DRAFT_UPDATED`, `DRAFT_CANCELLED`, `PUBLISHED`, `PUBLISHED_NEW` |
| `actorType` | `USER` or `SNIFFER_DIFFER` |
| `clerkUserId` | Clerk user id, or `null` for automated actors |
| `actorDisplayName` | e.g. the admin's name, or the literal `"Sniffer Differ"` |
| `changes` | `Json?` — array of `{ property, currentValue, newValue }` display strings, or `null` |
| `createdAt` | |

**Actor resolution.** Controllers call `ClerkService.buildClerkActor(req)`, which returns `{ actorType: 'USER', clerkUserId, actorDisplayName }` when `getAuth(req)` yields a Clerk user id, and otherwise falls back to `{ actorType: 'SNIFFER_DIFFER', clerkUserId: null, actorDisplayName: 'Sniffer Differ' }`. In practice that means **a request authenticated via the `ADMIN_OVERRIDE_KEY` path rather than a Clerk session is attributed to `SNIFFER_DIFFER`** — that appears to be exactly how the automated worker authenticates (see the guard description in the conventions doc). Display names are cached in-process for 1 hour to keep an external Clerk round-trip off the publish hot path.

**When rows are written**

| Trigger | Event | `changes` |
|---|---|---|
| New draft created (human or `sd-draft-new`) | `DRAFT_CREATED` | every non-empty field as `Not specified → value` |
| First edit of a published incentive | `DRAFT_CREATED` | live vs. proposed |
| Subsequent edit of an open draft | `DRAFT_UPDATED` | previous draft vs. new draft; **skipped entirely if empty** |
| Draft cancelled (from `DRAFT_EDIT`) | `DRAFT_CANCELLED` | `null` |
| Publish of an existing incentive | `PUBLISHED` | pre-publish live vs. published |
| Publish promoting a `DRAFT_NEW` | `PUBLISHED_NEW` | all fields |
| Description / filing-steps direct publish | `PUBLISHED` | single-property entry; skipped if unchanged |
| Description / filing-steps publish **rejected** for wrong status | `PUBLISHED` | single entry describing the rejection |

**Publish-path logging is fire-and-forget.** `IncentivePublishService.fireAndForgetChangeLog` chains the pre-started diff promise to the change-log insert and lets it run after the HTTP response is sent, catching and logging failures rather than surfacing them. The rationale in the comments: the diff is the single largest chunk of work in the publish flow and its only consumer is the audit log. **Practical consequence:** immediately after a publish returns `200`, the change-log row may not exist yet, and if the deferred work throws, the publish still succeeded but the audit row is missing (the error is logged/Sentry-reported). Draft-path logging, by contrast, is awaited inline.

---

## 6. The sniffer-differ system

### 6.1 What it is and why

"Sniffer-differ" is the name for the pipeline that **sniffs** external source pages and **diffs** what it finds against what the API currently stores. The scraping/extraction worker itself is not in this repository — this API holds the configuration, builds and enqueues the jobs, records failures, and exposes the write-back endpoints the worker uses to report results.

The shape of the integration, as visible from this side:

```
  admin UI / cron ──▶ POST /v1/incentive/admin/sniffer-differ/queue[...]
                            │
                            ▼
                    QueueService builds a payload containing
                    BOTH the current incentive state AND the
                    per-incentive scrape config
                            │
                            ▼
                    CacheManagerService.addToCacheManager()
                    HTTP POST {CACHE_MANAGER_URL}/v1/lists
                    → Redis list "sniffer-differ:queue"
                            │
                            ▼
                    [ external sniffer-differ worker ]
                    fetches links, extracts fields, compares
                            │
        ┌───────────────────┼──────────────────────────────┐
        ▼                   ▼                              ▼
  PUT .../draft-restricted   PUT .../publish-description   PATCH .../sniffer-differ/last-run
  (stage changes for         PUT .../publish-filing-steps   (store raw result + timestamp)
   human review)             (write prose straight to live)
```

Because the worker's staging path is `draft-restricted` (§3.3), a detected change lands as `draftIncentiveData` with `reviewStatus = DRAFT_EDIT` and a `DRAFT_CREATED`/`DRAFT_UPDATED` audit row attributed to `SNIFFER_DIFFER`. **The live record is unchanged until a human reviews the diff and publishes.** The one deliberate exception is description and filing-steps content, which the run options can authorize the worker to publish directly.

> The flow above is inferred from the payload shapes, the auth/actor plumbing, and which endpoints exist — the worker itself isn't in this repo, so treat the arrows on the right-hand side as the strongly-implied contract rather than something asserted in code comments.

### 6.2 Configuration — *what is watched and how*

`src/incentive/sniffer-differ/configuration/configuration.service.ts`, model `SnifferDifferConfiguration` (1:1 with `Incentive` via a unique `incentiveId`). Plain CRUD (`create` 409s if one already exists; `get`/`update`/`delete` 404 if absent). A default row is created automatically whenever a new incentive draft is created.

Configuration splits into two halves:

**Fetch/extraction settings:**

| Field | Meaning |
|---|---|
| `exportFormat` | `MARKDOWN` (default) or `HTML` — the form in which the fetched page is handed to extraction. |
| `useOnlyMainContent` | Default `true` — strip nav/footer/boilerplate and extract only the main content region. |
| `enhancedProxy` | Default `false` — an escalated fetch path, presumably for pages that block ordinary scraping. |
| `cookieKeyValues` | `Json` array of `{ key, value }` — cookies to send. Needed for source pages behind a consent wall or region gate. |

**Per-segment LLM prompt overrides** — one general `customInstructions` plus four segment-specific ones: `customInstructionsAdmin`, `customInstructionsDescription`, `customInstructionsEligibilityCriteria`, `customInstructionsFilingSteps`. These mirror the `runAdminData` / `runDescription` / `runEligibilityCriteria` / `runFilingStep` run flags exactly, so the extraction appears to be segmented into those four concerns and each can be given page-specific guidance ("the rebate amount is in the table under 'Current Funding'", etc.). This is the main tuning knob when a particular state's page keeps getting mis-parsed.

**Last-run result:** `lastResultData` (`Json?`) and `lastResultTime`. `updateConfigurationForLastResult` **upserts** — if no config row exists it creates one with just these fields — and is exposed via `PATCH /v1/incentive/admin/sniffer-differ/last-run`. This is how the worker reports back what it saw on the most recent run, giving reviewers the raw extraction alongside the proposed draft.

**Note:** the `SnifferDifferConfiguration` model carries no schedule/cadence fields. Nothing in this repository schedules sniffer-differ runs — the "periodically" part is driven externally (cron or internal tooling hitting the queue endpoints).

### 6.3 Queue — *pending work for the worker*

`src/incentive/sniffer-differ/queue/queue.service.ts`. This service does not own a queue; it **builds job payloads and pushes them to an external Cache Manager service** over HTTP (`CacheManagerService`, `POST {CACHE_MANAGER_URL}/v1/lists` with an `X-Token` header, 3 attempts with linear backoff, retrying only on network or 5xx errors). The Cache Manager owns the actual Redis list.

Every job is `{ listName, type, priority, payload }`:
- `listName`: always `sniffer-differ:queue` (`ListName.SnifferDifferQueue`).
- `type`: `incentive-monitor`, `new-incentive`, or `summarize-eligibility-criteria` — one shared list, discriminated by type.
- `priority`: `normal` or `high` (retries use `high`).

**Run options** (`SnifferDifferRunOptionDto`) select which segments run and which auto-publish:

| Flag | Default | Meaning |
|---|---|---|
| `runAdminData` | `true` | Extract administrator/contact/amount/date fields |
| `runEligibilityCriteria` | `true` | Extract eligibility rules |
| `runFilingStep` | `true` | Extract filing steps |
| `runDescription` | `false` | Regenerate the description prose |
| `publishFilingStep` | `false` | Publish extracted filing steps straight to live |
| `publishDescription` | `false` | Publish the generated description straight to live |

**`addIncentiveMonitorToSnifferDifferQueue(ids, priority, runOptions)`** — the core builder. For each id it loads the full incentive and assembles an `IncentiveMonitorPayload` carrying:
- `existingIncentiveData` — a denormalized snapshot of the current live state (amount, administrator fields, deadline, category/source/type names, `conditionGrouping` tree, description, expiration date, filing steps, waitlist/published flags, product class, slug, title, `upto`). **This is what makes the "differ" half possible:** the worker receives the current values inline and can compare them to what it extracts, rather than needing to call back for them.
- `links` — **only links with `enabledForSnifferDiffer === true`**. This is the per-link kill switch: a record can have display-only links (a FAQ, a PDF) that are excluded from scraping.
- `eligibilityCriteriaSummary` — the `IncentiveSummary.criteriaSummary` text (§7), presumably as extraction context.
- The whole scrape config (export format, main-content flag, enhanced proxy, cookies, all five custom-instruction fields), with sensible fallbacks when no config row exists.
- The run-option flags.

Failures are per-id, not per-batch: an id that throws is pushed to `failedIds`, logged, **and recorded as a `SnifferDifferFailure`** (§6.5); processing continues. The method returns `{ successfulIds, failedIds, missingIncentiveIds }`.

**Bulk and targeted variants:**

| Method | Scope | Run options |
|---|---|---|
| `addAllActiveIncentivesToQueue` | all `includeInSnifferDiffer && !isDeleted` | caller-supplied |
| `queueAllActiveIncentivesForFilingSteps` | same | filing steps only, **auto-publish on** |
| `queueAllActiveIncentivesForDescription` | same | description only, **auto-publish on** |
| `queueNewIncentiveForSnifferDiffer` | one new incentive | n/a — `NewIncentivePayload` (links, slug, title, cookies, instructions, export format) |
| `retryFailedIncentives` | every unresolved failure | all four `run*` on, no auto-publish, **high** priority |
| `retrySpecificIncentive(id)` | one id | same as above |

Two behaviours worth flagging:
- **`addAllActiveIncentivesToQueue` first marks every unresolved `SnifferDifferFailure` as resolved** ("we're starting fresh"), then posts a Slack message, then enqueues. So a full run *clears the failure board* before it begins; anything that fails again re-appears.
- **Retries resolve their own failures** — after a successful re-enqueue, the corresponding unresolved failure rows are flipped to `isResolved: true`.

The bulk endpoints return `202 Accepted` immediately and let the enqueue loop run detached (`void this.queueService...`), since walking every active incentive and posting each job over HTTP is slow.

### 6.4 Excluded — *things intentionally skipped*

`src/incentive/sniffer-differ/excluded/excluded.service.ts` is a one-method read service: list every incentive where `includeInSnifferDiffer === false && isDeleted === false`, returning `{ id, slug, title }` sorted by slug.

There is no dedicated exclusion table — exclusion is the `includeInSnifferDiffer` boolean on `Incentive` (default `true`, so **everything is monitored unless someone opts it out**), and this service is simply the inverse view of the "all active" query the queue service uses. Its purpose appears to be giving reviewers an auditable answer to "what are we deliberately *not* watching, and why hasn't anyone noticed?" — the kind of list that quietly grows and needs periodic review.

Note the two levels of opt-out: `includeInSnifferDiffer` on the incentive (skip the whole record) and `enabledForSnifferDiffer` on each `IncentiveLink` (skip one URL but keep monitoring the rest).

### 6.5 Failures — *what happens when a check fails*

`src/incentive/sniffer-differ/failures/failures.service.ts`, model `SnifferDifferFailure` (`incentiveId`, `errorMessage`, `errorDetails` JSON, `isResolved`, `createdAt`, `resolvedAt`).

The key design decision is in `createFailure`: **one open failure per incentive.** If an unresolved failure already exists for that incentive, the existing row is *updated* (new message, new details, `createdAt` bumped to now) instead of a new row being inserted. A source page that has been broken for weeks produces one row showing the latest error, not hundreds — the failures list stays a usable work queue rather than a log.

The rest is CRUD plus lifecycle: `getFailures` (paginated, filterable by `incentiveId` and `isResolved`, includes the incentive's id/title/slug for display), `getFailureById`, `getUnresolvedFailures`, `deleteFailure`, and `updateFailure` — which manages `resolvedAt` automatically (set on resolve if not already set, cleared on un-resolve).

Failures are created from the queue-building path in this API (an incentive that can't be loaded or whose payload can't be assembled). Given that `errorDetails` is a free-form JSON blob and the model is exposed through admin endpoints, the external worker very likely posts its own scrape/extraction failures here too — that would be the natural way for "the state's site returned 403" to reach a human.

Resolution happens three ways: explicitly via `updateFailure`, implicitly when a retry succeeds, and wholesale when a full all-active run starts.

### 6.6 Slack notifications

The sniffer-differ paths post to a dedicated `snifferDiffer` Slack channel (`SlackService.sendBoltMessage`) on: a full all-active run starting (`👀`), a filing-steps bulk run (`📋`), a description bulk run (`📝`), and a restricted-draft lookup-resolution failure. All Slack calls are `.catch()`-guarded so a Slack outage never fails the operation.

---

## 7. The summary queue (distinct from sniffer-differ's queue)

`src/incentive/summary/queue/queue.service.ts` is a *different* `QueueService` — imported aliased as `SummaryQueueService` in the module — for a different job type.

Its job is refreshing the **eligibility-criteria summary**: a plain-language rendering of an incentive's condition tree, stored on `IncentiveSummary` alongside `highestValue`/`lowestValue`. `addEligibilityCriteriaSummaryToQueue(ids)` builds a `SummarizeEligibilityCriteriaPayload` (`amount`, `description`, the `conditionGrouping` tree, `id`, `incentiveId`, `slug`) and enqueues it. `addAllEligibilityCriteriaSummariesToQueue()` does the same for every active incentive id.

**How it relates to the sniffer-differ queue:** it posts to the *same* Cache Manager list (`ListName.SnifferDifferQueue`) with a different discriminator (`ListType.SummarizeEligibilityCriteria`). So it shares transport and worker infrastructure but is a distinct job: sniffer-differ jobs read the outside world and propose corrections; summary jobs read *our own* condition tree and generate prose from it. It also processes in batches of 5 concurrent workers, where the sniffer-differ builder is strictly sequential.

The results come back through `EligibilityCriteriaService.upsertEligibilityCriteriaSummary` (`src/incentive/summary/eligibility-criteria/eligibility-criteria.service.ts`), a simple upsert on `IncentiveSummary`.

The loop closes at publish time: `PublishController` fires **both** a summary enqueue and a description-generation enqueue after a successful publish (when `sendRedisMessages` is true), both fire-and-forget with the comment that neither is user-critical at that moment. So publishing an incentive whose eligibility rules changed automatically schedules a fresh summary — and that summary is fed back into the *next* sniffer-differ run as `eligibilityCriteriaSummary` context.

---

## 8. Caching and invalidation on publish

`src/incentive/incentive-cache/incentive-cache.service.ts` fronts the published-incentive read path with Redis. Keys (`src/incentive/cache-keys.ts`):

| Key | Contents |
|---|---|
| `incentive:id:{uuid}` | Full denormalized incentive: row + category/type/source/product-class, links, child incentives, non-stackable group, **and the hydrated `conditionGrouping` tree** |
| `incentive:byState:{stateId}` | Array of incentive ids for that state. Federal uses `stateId = 99` (`FEDERAL_STATE_ID`) |
| `state:code:{code}` | State lookup by two-letter code |
| `incentive:conditionGrouping:{id}` | Condition tree by incentive id |

Reads (`getActiveStateAndFederalIncentives`) fetch the state index plus the federal index, dedupe, `MGET` the payloads, and filter to active (`isPublished` && within `effectiveOn`/`effectiveUntil`/`expirationDate` as of end-of-day). **Any miss or Redis error falls back to the database** and, on a miss, kicks a lock-guarded background warm (`incentive-cache:warm:lock`, 60 s TTL) so a cold cache doesn't trigger a stampede. The cache is warmed on module init and can be warmed manually via `POST /v1/devops/incentive-cache-warm`.

**On publish**, `refreshCacheAfterPublish` is called with the changed-subtable set and the updated scalar columns, and takes one of two paths:

- **`changedSubtables` is empty and the key is warm** → merge the scalars into the cached JSON and write it back. Zero DB queries.
- **Any sub-table changed, or the key is cold** → full refetch via `updateCacheForIncentive`: re-read the incentive with all includes plus the condition tree (in parallel) and overwrite the key. New incentives are also appended to their state index.

Two safety properties are stated explicitly in the comments and are the reason this is awaited rather than deferred:

1. **Never return success with a stale cache.** The public engine evaluates eligibility from the cached `conditionGrouping` tree, so a stale key means wrong eligibility results even though Postgres is correct. Errors from the refresh therefore propagate and **fail the publish**.
2. **Bounded latency, with invalidation as the fallback.** The refresh races a 3 s timeout (`PUBLISH_CACHE_REFRESH_TIMEOUT_MS`). On timeout the service **deletes** `incentive:id:{id}` so reads fall back to the DB, then kicks a background full refresh. If even the delete fails, the publish fails — because at that point staleness can't be ruled out.

Soft-deleting an incentive calls `removeIncentive(id, stateId)`, which deletes the key and removes the id from the state index (failures here are logged, not thrown).

---

## 9. Hard delete vs. soft delete

The default for a *published* incentive is a **soft delete** — `IncentivesService.softDeleteIncentive` sets `isDeleted: true`, bumps `updatedAt`, and evicts the record from Redis. The row and all its history survive; the active-incentive filter and every "active" query exclude it.

**Hard delete is reserved for records that were never live.** Both `softDeleteIncentive` and `cancelDraft` check first: if `reviewStatus === DRAFT_NEW`, they call `hardDeleteIncentive` instead. The reasoning is straightforward — a `DRAFT_NEW` incentive has never been published, has no consumers, and leaving tombstones for abandoned drafts would clutter the data.

`src/incentive/incentive-hard-delete.util.ts` is a plain exported function (not a service), available in both transactional and non-transactional form, deleting in FK-safe order:

1. `SnifferDifferFailure` rows
2. `SnifferDifferConfiguration` row
3. `NonStackableIncentiveGroupMember` rows — both memberships *of* this incentive and members *of groups it owns*
4. `NonStackableIncentiveGroup` rows it owns
5. The condition tree (`removeIncentiveCriteria`, same breadth-first parent-pointer walk as the publish path)
6. `IncentiveFilingStep`, `IncentiveSummary`, `IncentiveLink` rows
7. Null out `parentIncentiveId` on any children (orphan rather than cascade-delete)
8. The `Incentive` row itself

`IncentiveChangeLog` is *not* deleted explicitly — its relation declares `onDelete: Cascade`, so Postgres removes the audit rows with the incentive.

Being a bare function rather than a service is what lets `IncentiveDraftService`, `IncentivesService`, and any transactional caller share it without a circular dependency through the Nest DI graph.

---

## 10. Metrics

`src/incentive/metrics/metrics.service.ts` is narrower than its location suggests: it tracks **partner API call volume**, not incentive-content health.

`getPartnerApiCallMetrics()` returns a dashboard keyed by partner display name — currently a hardcoded set of four partner UUIDs mapped to `MBUSA`, `Nissan`, `Hyundai`, `Genesis`, in that fixed display order — each with call counts over four windows: `last7Days`, `last30Days`, `last90Days`, `lastYear`.

Implementation notes: one raw SQL query over `partner_api_calls` using Postgres `COUNT(*) FILTER (WHERE ...)` to compute all four windows in a single pass (rather than four queries), bounded to 365 days; `bigint` counts converted to `Number`; partners with no rows render as zeros rather than being omitted. Results are memoized in-process for **5 minutes**.

Because partner ids and display names are compile-time constants, **adding a partner to this dashboard requires a code change**. Note also that the in-process cache means each API instance has its own copy, so numbers can differ slightly between replicas within the TTL window.

There is no equivalent service tracking incentive-content metrics (draft age, publish frequency, sniffer-differ hit rate). The operational visibility for the content pipeline comes instead from the failures table, the excluded list, `lastResultTime` on each configuration, the change log, and the Slack channel.

---

## 11. Quick reference — file map

| Concern | Path |
|---|---|
| Draft create / edit / cancel / read | `src/incentive/incentive-draft/incentive-draft.service.ts` |
| Draft ⇄ DTO normalizers, Prisma includes | `src/incentive/incentive-draft/incentive-draft.interface.ts` |
| Field-by-field diff, normalizers, changed-subtable set | `src/incentive/incentive-draft-diff/incentive-draft-diff.service.ts` |
| Restricted (locked-field) draft writer | `src/incentive/incentive-draft-restricted/incentive-draft-restricted.service.ts` |
| Publish transaction, criteria tree rewrite | `src/incentive/incentive-publish/incentive-publish.service.ts` |
| Description-only publish | `src/incentive/incentive-publish-description/incentive-publish-description.service.ts` |
| Filing-steps-only publish | `src/incentive/incentive-publish-filing-steps/incentive-publish-filing-steps.service.ts` |
| Filing steps batch read | `src/incentive/filing-steps/filing-steps.service.ts` |
| Filing steps display formatting | `src/incentive/filing-steps/format-filing-steps-for-display.ts` |
| Audit log write/read | `src/incentive/incentive-change-log/incentive-change-log.service.ts` |
| Hard delete (FK-safe) | `src/incentive/incentive-hard-delete.util.ts` |
| Soft delete | `src/incentive/incentive.service.ts` (`softDeleteIncentive`) |
| Sniffer-differ scrape config | `src/incentive/sniffer-differ/configuration/configuration.service.ts` |
| Sniffer-differ job building / enqueue | `src/incentive/sniffer-differ/queue/queue.service.ts` |
| Sniffer-differ exclusion list | `src/incentive/sniffer-differ/excluded/excluded.service.ts` |
| Sniffer-differ failure tracking | `src/incentive/sniffer-differ/failures/failures.service.ts` |
| Sniffer-differ payload/DTO types | `src/incentive/interfaces/sniffer-differ/*.interface.ts` |
| Eligibility-summary queue | `src/incentive/summary/queue/queue.service.ts` |
| Eligibility-summary upsert | `src/incentive/summary/eligibility-criteria/eligibility-criteria.service.ts` |
| Redis cache + publish invalidation | `src/incentive/incentive-cache/incentive-cache.service.ts` |
| Cache key builders | `src/incentive/cache-keys.ts` |
| External queue transport | `src/external/cache-manager/cache-manager.service.ts` |
| Actor resolution for audit rows | `src/external/clerk/clerk.service.ts` (`buildClerkActor`) |
| Prisma models & enums | `prisma/schemas/incentive.prisma`, `prisma/schemas/schema.prisma` |
| Module wiring | `src/incentive/incentive.module.ts` |
