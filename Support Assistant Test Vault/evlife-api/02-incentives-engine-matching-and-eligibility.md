# The Incentives Engine — Matching, Eligibility & Value Calculation

This document explains the **core business logic** of EV Life's incentives engine: how the system decides which incentive programs a particular vehicle, buyer, and location qualify for, and how it computes the dollar value of each match.

It is conceptual/architectural. It does **not** document HTTP endpoints — the public `incentives-finder-by-trim` and `incentives-finder-with-climate` routes, their request/response shapes, and the admin CRUD surface are covered in the other files of `docs/rag-api/`. Read [00-overview-and-conventions.md](00-overview-and-conventions.md) first for auth, versioning, and the response envelope. The incentive **data lifecycle** (drafts, review status, publishing, sniffer-differ change detection) is covered in its own document; this file only notes where publishing touches the runtime cache.

Everything below lives under `src/incentive/`.

---

## 1. What an "incentive" is in this system

An **incentive** is a single named government or utility program that reduces the cost of going electric — a federal tax credit, a state rebate, a utility bill credit, an HOV decal, a discounted electricity rate, and so on. In the database (`prisma/schemas/incentive.prisma`, model `Incentive`) each one is a row identified by a human-readable, state-prefixed `slug` (e.g. `usa-chargerCredit`, `ca-hov`, `wa-instantRebate`, `ca-ladwpChargerRebate`) plus a UUID `id`.

An incentive carries three kinds of information:

1. **Classification** — four lookup dimensions plus a state, described below.
2. **Value and copy** — `amount` (integer dollars), `amountDetail`, `title`, `description`, filing steps, links, administrator contact details, `timeToReceive`, `deadlineInDays`/`deadlineStartsFrom`.
3. **Eligibility rules** — a tree of conditions (`IncentiveConditionGrouping` → `IncentiveCondition`). This is what the engine evaluates.

### 1.1 The four classification dimensions

These are lookup tables whose numeric IDs are mirrored in `src/enums/incentive.enum.ts`. **The enum values must stay in sync with the lookup table IDs in the database.**

**`IncentiveSource`** — who funds/administers the program. This is the "federal vs state vs utility" axis:

| ID | Value | Meaning |
|---|---|---|
| 1 | `AQMD` | Air Quality Management District (mostly California regional districts) |
| 2 | `CITY` | Municipal program |
| 3 | `COUNTY` | County program |
| 4 | `ELECTRIC_UTILITY` | Utility program (PG&E, LADWP, SMUD, SELCO, …) |
| 5 | `FEDERAL` | Federal program |
| 6 | `OTHER` | Anything else |
| 7 | `STATE` | Statewide program |

**`IncentiveCategory`** — *when* in the purchase journey the value shows up. This drives how amounts are summed and grouped in the response:

| ID | Value | Meaning |
|---|---|---|
| 1 | `ENVIRONMENTAL` | Non-monetary/environmental benefit |
| 2 | `PERK` | Non-cash perk (HOV decal, free parking, toll discounts) |
| 3 | `POSTPURCHASE` | Money received *after* the sale (tax credits, mail-in rebates) — "deferred" |
| 4 | `PREPURCHASE` | Money that reduces the transaction itself (point-of-sale rebates) |

**`IncentiveProductClass`** — what the money is for:

| ID | Value |
|---|---|
| 1 | `CHARGER` |
| 2 | `VEHICLE` |

**`IncentiveType`** — the mechanism: `BILL_CREDIT_REWARDS` (1), `DISCOUNTED_ELECTRICITY_RATE` (2), `FREE_CHARGER` (3), `GRANT` (4), `HOV_DECAL` (5), `MISC_PERK` (6), `POINT_OF_SALE` (7), `REBATE` (8), `SALES_TAX_EXEMPTION` (9), `TAX_CREDIT` (10), `VEHICLE_RETIREMENT` (11).

Each dimension is exposed as a lookup service/controller under `src/incentive/lookups/`, and each lookup row also carries a `displayName` and a `meta.color` used by the admin UI (`LookupItemForDisplay` in `src/incentive/interfaces/incentives.interface.ts`).

### 1.2 State scoping and the federal pseudo-state

Every incentive has a `stateId`. **Federal incentives are stored under the sentinel state ID `99`** (`FEDERAL_STATE_ID` in `src/incentive/cache-keys.ts`; also `federalStateId` in `src/incentive/income-guideline/income-guideline.constants.ts`). This is the engine's first and coarsest eligibility filter: a lookup for a California buyer loads *only* state `CA` incentives plus state `99` incentives. A New York program is never even considered for a California request.

Two other state IDs are special-cased for income guidelines: Alaska = `2`, Hawaii = `11` (federal poverty guidelines differ in those two states).

### 1.3 Relationships between incentives

- **`childIncentives` / `parentIncentive`** — an incentive can nest sub-incentives (e.g. tiered awards under one umbrella program). Children are carried through to the display payload on the parent.
- **Non-stackable groups** (`nonStackableGroup` / `nonStackableIncentiveGroupMember`) — a many-to-many structure declaring "these programs cannot be claimed together." Important: **the engine does not automatically drop non-stackable incentives.** It returns them all and flags each one with `isNonStackable: true` (see §6.3), leaving the choice to the consuming UI.
- **`incentiveSummary`** — a 1:1 side table holding an AI/human-authored plain-English `criteriaSummary` plus `highestValue`/`lowestValue` (see §7).

### 1.4 Activity window

An incentive is only *live* if all of the following hold, evaluated in `IncentiveCacheService.isActiveIncentive` against `dayjs().endOf('day')`:

- `isPublished === true`
- `effectiveOn` is null **or** before end-of-today
- `effectiveUntil` is null **or** after end-of-today
- `expirationDate` is null **or** after end-of-today

`isDeleted` rows are excluded at the query level. `isWaitlisted` is metadata only — waitlisted incentives are still returned and it's up to the caller to present them appropriately.

> Note: the request's `customer.hideExpired` flag is passed into the engine as a fact but is **not** the mechanism that hides expired programs. Expiry filtering happens unconditionally in the cache/DB-read layer above the engine.

---

## 2. The two runtime object shapes

There are two distinct `Incentive` interfaces and confusing them is a common source of bugs:

| File | Interface | Used for |
|---|---|---|
| `src/incentive/interfaces/incentives-engine.interface.ts` | `Incentive` | The **engine's** input: fully hydrated DB row incl. `conditionGrouping`, `incentiveCategory`, `incentiveSource`, `nonStackableGroup`, `childIncentives`. This is what lives in Redis. |
| `src/incentive/interfaces/incentives-engine.interface.ts` | `IncentiveDisplay` | The engine's **output** shape: lookup objects flattened to their `name` strings, no condition tree, no internal IDs beyond `id`/`slug`. |
| `src/incentive/interfaces/incentives.interface.ts` | `Incentive`, `IncentiveForSearchList`, `IncentiveForExport`, draft/publish Zod schemas | The **admin/CRUD** view of an incentive. Not used by the matching engine. |

The engine never leaks `conditionGrouping` to API consumers — `toIncentiveDisplay()` drops it.

---

## 3. End-to-end pipeline

```
HTTP request (trim slugs + zip + household + tax status …)
        │
        ▼
  API layer  src/api/incentives/incentives-finder-by-trim/…service.ts
             src/api/incentives/incentives-finder-with-climate/…service.ts
   ├── LocationService.getLocationByZipCode(zip)  →  city, county, state, lat/lng, stateId
   ├── VehicleTrimService.getVehicleTrimBySlug(slug) (per slug) → MSRP, fuelType, GVWR, year, …
   └── builds IncentiveFinderDto { customer, location, vehicles[], groupIncentives }
        │
        ▼
  IncentivesFinderService.findIncentives()          src/incentive/incentives-finder/
   ├── IncentiveCacheService.getStateByCode(state)   → { id }
   └── IncentiveCacheService.getActiveStateAndFederalIncentives(stateId)
                                                     → candidate Incentive[] (state + 99, active only)
        │  (loop, one pass per vehicle)
        ▼
  IncentivesEngineService.getIncentivesByCarAndLocation()   src/incentive/incentives-engine/
   ├── assembleIncentiveCriteria()  ── IncomeGuidelineService.calculateProgramPovertyLevels()
   │        → CustomerPovertyVehicleData (one flat "facts" object)
   ├── IncentivesBrainService.calculateAvailableIncentives(candidates, facts)
   │        → matched Incentive[] with adjusted `amount`
   └── formatIncentiveResponse() → IncentiveDetail (sums, grouping, display mapping)
        │
        ▼
  (with-climate variant only) ClimateSummaryService adds a per-vehicle climateSummary
        │
        ▼
  IncentiveDetail[] — one entry per requested vehicle
```

### 3.1 Step 1 — request assembly (API layer)

The two public finder services (`IncentivesFinderByTrimService`, `IncentivesFinderWithClimateService`) do the same thing: resolve the zip code to a `Location`, resolve each trim slug to vehicle attributes, and pack both plus the customer's answers into an `IncentiveFinderDto` (`src/incentive/interfaces/incentives-finder.interface.ts`, Zod-validated).

Notable defaults applied here: `estimatedPrice: 0`, `hideExpired: true`, `groupIncentives` defaults to `true`, `loanType` defaults to `LoanType.New` when the caller omits `vehicleCondition`, and `airQualityDistrict`/`utility` default to `''`. Several vehicle fields the engine *can* reason about are hard-coded to `0` by these services (`awdFwd`, `connectionTypes`, `kwhPer100MilesEpa`, `maxAcIntakeKw`, `mpg`) — rules written against those facts will not behave meaningfully on these public routes.

The **climate** variant is purely additive: it runs the identical incentive pipeline, then decorates each result with a climate/TCO summary computed by `src/climate/calculator/summary/summary.service.ts`. **Climate data never influences incentive eligibility.**

### 3.2 Step 2 — candidate selection (`IncentivesFinderService`)

```ts
const state = await this.incentiveCacheService.getStateByCode(location.state);   // throws if unknown
const stateAndFederalIncentives =
  await this.incentiveCacheService.getActiveStateAndFederalIncentives(state.id);
```

The same candidate list is reused for every vehicle in the request; the engine loop then runs once per vehicle. The DTO's `location.airQualityDistrict` is renamed to `aqd` on the way into the engine.

### 3.3 Step 3 — fact assembly (`IncentivesEngineService.assembleIncentiveCriteria`)

The engine flattens customer + poverty flags + location + vehicle into a **single flat object**, `CustomerPovertyVehicleData`. This object *is* the entire universe of facts a rule can reference. Keys are merged in this order (later keys win): poverty levels → customer → location → vehicle.

| Fact key | Source | Notes |
|---|---|---|
| `<guidelineName>_consideredImpoverished` | `IncomeGuidelineService` | boolean, one per configured guideline — see §5 |
| `carScrapOrRetire` | customer | drives vehicle-retirement / "Replace Your Ride" programs |
| `estimatedPrice` | customer | |
| `hideExpired` | customer | |
| `householdIncome`, `householdSize` | customer | also feed the poverty calc |
| `loanType` | customer | `new` / `used` / `refinance` / `lease-buyout` |
| `taxFilingStatus` | customer | `Single`, `Married filing Jointly`, `Married filing Separately`, `Head of Household` |
| `aqd` | location | air-quality district name |
| `city`, `county`, `state`, `zipCode`, `utility`, `latitude`, `longitude` | location | |
| `counties` | location | **duplicate of `county`** — many legacy rules target `counties` |
| `MSRP`, `base_model_MSRP` | vehicle | MSRP caps are extremely common |
| `battery_size_kwh`, `electric_range_in_miles_epa`, `kwh_per_100_miles_epa`, `mpg`, `mpg_e`, `max_ac_intake_kw` | vehicle | |
| `fuel_type` | vehicle | `BEV` / `PHEV` / `HEV` / `FCEV` / `ICE` |
| `gross_vehicle_weight_rating` | vehicle | **nullable** — see the fail-closed rule in §4.4 |
| `make`, `model`, `type` (body type), `year`, `slug` | vehicle | |

Note the deliberate mixed naming: customer/location facts are camelCase, vehicle facts are snake_case. This does not matter at match time because **the brain lowercases every fact key and every `sourceField` before comparison** (`getCaseInsensitiveFacts`). Fact **values**, however, are compared case-sensitively — a rule `state EQUAL "CA"` will not match `"ca"`.

### 3.4 Step 4 — rule evaluation (`IncentivesBrainService`) → §4

### 3.5 Step 5 — response shaping (`IncentivesEngineService.formatIncentiveResponse`) → §6

---

## 4. How eligibility matching works

### 4.1 The condition tree

Eligibility is a recursive tree stored across two tables and materialized as `ConditionGrouping` (`src/incentive/interfaces/incentives-engine.interface.ts`):

```ts
interface ConditionGrouping {
  id: string;
  operator: 'AND' | 'OR';
  conditions?: Condition[];            // leaf rules
  conditionGroupings?: ConditionGrouping[];  // nested groups
}
```

A single **root** grouping per incentive is identified by `incentive_id IS NOT NULL AND grouping_id IS NULL`; descendants link to their parent via `grouping_id`. `IncentiveConditionGroupingService.getIncentiveConditionGrouping(id)` fetches the whole subtree with **one recursive CTE** (collecting subtree IDs) plus **one `findMany`** to hydrate conditions, then reassembles the nested DTO in memory — this replaced an older O(depth) query loop. `getConditionGroupingTrees()` is the bulk variant used during cache warming: it loads *every* grouping in the database once and builds all trees client-side.

**Publish-time invariant:** a grouping may contain conditions **or** nested groupings, never both at the same level, and any grouping that contains anything must declare `AND` or `OR`. This is enforced by `publishConditionGroupingSchema` in `src/incentive/interfaces/incentives.interface.ts`. Older draft data validated by the looser `conditionGroupingSchema` may still violate the operator requirement.

### 4.2 A single condition

```ts
interface Condition {
  source: IncentiveConditionSource;       // CUSTOMER_FIELD | VEHICLE_FIELD
                                          // | INCENTIVE_PARAMETER | CUSTOMER_POVERTY_LEVEL_FIELD
  sourceField: string;                    // the fact key, e.g. "MSRP", "fuel_type", "counties"
  operator: IncentiveConditionOperator;   // EQUAL, NOT_EQUAL, LESS_THAN, LESS_THAN_INCLUSIVE,
                                          // GREATER_THAN, GREATER_THAN_INCLUSIVE,
                                          // IN, NOT_IN, CONTAINS, DOES_NOT_CONTAIN
  valueType: IncentiveConditionValueType; // INTEGER | FLOAT | BOOLEAN | STRING
                                          // | ARRAY_OF_STRINGS | ARRAY_OF_NUMBERS
  value: string | number | boolean;       // stored as text; comma-separated for array types
  outcome: IncentiveConditionOutcome;     // INCENTIVE_DISPLAY | INCENTIVE_HIDE
                                          // | INCENTIVE_AMOUNT_INCREASE | INCENTIVE_AMOUNT_DECREASE
  outcomeValue?: number | null;           // required for the two AMOUNT outcomes
}
```

`source` is **descriptive metadata for the admin UI only** — matching is driven entirely by `sourceField` looked up against the flat fact object. `CUSTOMER_POVERTY_LEVEL_FIELD` labels the income-guideline booleans.

`valueType` controls how the stored string is cast before comparison (`castStringToType`):

| `valueType` | Cast |
|---|---|
| `INTEGER` | `parseInt(value)` |
| `FLOAT` | `parseFloat(value)` |
| `BOOLEAN` | `value === 'true'` |
| `ARRAY_OF_STRINGS` | `value.split(',')` |
| `ARRAY_OF_NUMBERS` | `value.split(',').map(parseInt)` |
| `STRING` / default | left as string |

Operators map 1:1 onto [`json-rules-engine`](https://www.npmjs.com/package/json-rules-engine) (v7) operator names via `operatorMap` in `incentive-helper.ts` (`EQUAL → equal`, `GREATER_THAN_INCLUSIVE → greaterThanInclusive`, `IN → in`, `DOES_NOT_CONTAIN → doesNotContain`, …). `IN`/`NOT_IN` test whether the *fact* is a member of the condition's array; `CONTAINS`/`DOES_NOT_CONTAIN` test whether the *fact* (an array) contains the condition's value.

### 4.3 Evaluation semantics (`IncentivesBrainService`)

`calculateAvailableIncentives(incentives, facts)` walks the candidate list one incentive at a time.

**Global short-circuit.** If `facts.loanType === LoanType.LeaseBuyout`, the method returns an **empty array immediately** — no incentive of any kind is offered on a lease buyout. This is the single most common reason a request returns nothing at all.

For every other request, per incentive:

1. `processConditionGrouping(incentive.conditionGrouping, facts, isRoot = true)` returns the list of **passed outcome events**.
2. If that list is **empty**, the incentive is dropped. Consequence: **an incentive with no condition tree at all is never returned.** Every live incentive must carry at least one condition — even an always-true one — to appear.
3. If any passed event has type `INCENTIVE_HIDE`, the incentive is dropped regardless of what else passed. `INCENTIVE_HIDE` is an explicit disqualifier and it wins.
4. Otherwise the amount is recomputed (§4.5) and the incentive is pushed onto the result list as a shallow copy with the new `amount`.

**Grouping recursion** (`processConditionGrouping`):

- Leaf conditions at this level are evaluated together by `evaluateBranchConditions` (below) and any resulting events are appended.
- Nested groupings are evaluated in parallel, then combined by this level's operator:
  - `AND` — **every** child grouping must return a non-empty event list; if so, all their events are flattened in. If any child is empty, none of the children's events propagate.
  - `OR` — children that returned events contribute; children that returned nothing are ignored. **All** passing children's events propagate (unlike the leaf-level OR, §4.4).

**Leaf evaluation** (`evaluateBranchConditions`) builds a throwaway `json-rules-engine` `Engine`, adds **one rule per condition**, runs it against the facts, and then applies the group operator to the successful results:

- `AND` is satisfied only when `results.length >= conditions.length` — i.e. *every* condition produced a success. All success events are returned.
- `OR` (or a missing/undefined operator, which is treated as `OR`) is satisfied when at least one rule succeeded — and returns **exactly one event**, not all of them.

### 4.4 Two behaviors that explain most "why didn't this match?" questions

**(a) Missing or null facts silently skip the rule, and AND fails closed.**

```ts
const sourceField = condition.sourceField?.toLowerCase();
if (sourceField && fact[sourceField] != null) {
  engine.addRule({ /* … */ });
}
```

A condition whose `sourceField` is absent from the fact object, or whose value is `null`/`undefined`, is **never added to the engine**. It cannot produce a success. Therefore:

- In an `AND` group, a null fact makes `results.length < conditions.length` → the whole group fails → **the incentive is not offered.** This is intentional and is called out in the interfaces: `gross_vehicle_weight_rating` is nullable precisely so that GVWR-gated programs fail closed when the trim's weight rating is unknown (there is a dedicated regression test for this in `incentives-brain.service.spec.ts`).
- In an `OR` group, a null fact just removes one path to qualification.
- Note this is a *null* check, not a falsy check — `false`, `0`, and `''` are real values and **are** evaluated. An income-guideline flag of `false` is evaluated (and fails an `EQUAL true` rule) rather than being skipped.

Practical consequence: if a buyer or trim record is missing a field a program depends on, the program disappears rather than appearing with a wrong value. When someone asks "why doesn't this Rivian qualify for X?", checking whether the trim has a null `grossVehicleWeightRating`, `mpgE`, `batterySizeKwh`, etc. is the first thing to do.

**(b) A leaf `OR` group yields only one outcome event.**

```ts
if (results.length > 0 && this.validBranchOr(operator, results)) {
  return [this.figureOrCondition(results) || (results[0].event as Event)];
}
```

The intent of `figureOrCondition` is "if several OR branches passed, prefer the one that changes the amount." As written it inspects `r.result.type`, but `json-rules-engine`'s `RuleResult.result` is a boolean, so the lookup never matches and the expression always falls through to `results[0].event` — **the first passing rule in insertion order**. So for an `OR` group where two conditions both pass and one carries `INCENTIVE_AMOUNT_INCREASE`, whether the increase applies depends on the order the conditions were stored in, not on their outcome. Tiered amount logic should therefore be authored as sibling `AND` groups (mutually exclusive bands), not as one `OR` group of overlapping conditions.

### 4.5 Value calculation

Once an incentive passes, its dollar value is derived from the base `amount` plus every amount-mutating event that passed:

```ts
decreaseValue = Σ outcomeValue where event.type === 'INCENTIVE_AMOUNT_DECREASE'
increaseValue = Σ outcomeValue where event.type === 'INCENTIVE_AMOUNT_INCREASE'
amount        = max(0, (incentive.amount ?? 0) - decreaseValue + increaseValue)
```

Key properties:

- Increases and decreases **stack additively** across all passing conditions in the tree; there is no "highest tier wins" logic at this layer.
- The result is **clamped at 0** — an incentive can never be reported as negative, but it *can* be reported as `$0` and still be returned in the list (relevant for perks and for programs whose value is fully means-tested away).
- The base `amount` on the incentive record is the *maximum* / headline value; `amountDetail` is free text used to caveat it (e.g. "up to", tiering language). The publish schema carries an `upto` boolean for the same purpose.
- `INCENTIVE_DISPLAY` outcomes carry no `outcomeValue` — they exist purely to make a condition count toward qualification.
- `outcomeValue` is *required* by publish validation whenever `outcome` is `INCENTIVE_AMOUNT_INCREASE` or `INCENTIVE_AMOUNT_DECREASE`.

---

## 5. Income guidelines (means testing)

Most modern EV incentives are income-gated. Rather than encoding AGI thresholds directly into conditions, the engine **precomputes a set of boolean "is this household below program threshold X?" flags** and exposes them as facts. `IncomeGuidelineService.calculateProgramPovertyLevels({ householdIncome, householdSize, state })` (`src/incentive/income-guideline/income-guideline.service.ts`) is called once per engine invocation, before rule evaluation.

### 5.1 The three guideline types

`IncomeGuidelineType` (Prisma enum): `FEDERAL`, `FEDERAL_EXTENDED`, `CUSTOM` (and `COUNTY`, currently unused by the calculation). Each row stores a `name` and a JSON `customData` blob whose shape depends on the type (`src/incentive/interfaces/income-guideline.interface.ts`).

**`FEDERAL`** — the raw Federal Poverty Level table for a given year. `customData.states` is a list of `{ stateId, baseAmount, increasePerPerson }`. Only three `stateId`s matter, resolved by `getStateId(state)`:

| Buyer's state | `stateId` used |
|---|---|
| `AK` | 2 (Alaska) |
| `HI` | 11 (Hawaii) |
| anything else | 99 (federal / contiguous 48) |

Alaska and Hawaii have materially higher FPL tables, which is why they are special-cased.

**`FEDERAL_EXTENDED`** — a *multiple* of a federal table, which is how real programs are actually written ("at or below 300% of FPL"). `customData` = `{ federalIncomeGuidelineId, multiplier, urls[] }`. The threshold is:

```
threshold = (baseAmount + (householdSize - 1) * increasePerPerson) * multiplier
flag      = householdIncome <= threshold
```

emitted as the fact **`<guidelineName>_consideredImpoverished`**. So a guideline named `FPL300` produces the fact `fpl300_consideredimpoverished` (recall all fact keys are lowercased at match time), and a condition targets it with `sourceField: "FPL300_consideredImpoverished"`, `valueType: BOOLEAN`, `operator: EQUAL`, `value: "true"`.

The `urls` array holds citations to the authoritative source for the multiplier.

**`CUSTOM`** — an explicit lookup table for programs that publish their own limits rather than referencing FPL (common for municipal utilities). `customData.guidelines` is a list of `{ householdSize, incomeLimit }`, matched on **exact** household size. If the household size isn't in the table, the flag is `false` — note this is *not* the "skip the rule" path of §4.4: the fact exists and is `false`, so an `EQUAL true` condition explicitly fails. Practically, a custom guideline must enumerate every household size it wants to support (typically 1–10, sometimes 1–8).

### 5.2 Output and consumption

`calculateProgramPovertyLevels` returns a plain `Record<string, boolean>` merging the custom and extended-federal flags, which `assembleIncentiveCriteria` spreads as the *first* layer of the fact object. Bare `FEDERAL` guidelines produce no flags of their own — they exist only as the base table that `FEDERAL_EXTENDED` rows multiply.

### 5.3 Failure modes worth knowing

- A `FEDERAL_EXTENDED` guideline whose parent `FEDERAL` guideline has **no row for the resolved `stateId`** silently produces **no fact at all** (the `.map()` returns `undefined` and is filtered out). Any `AND` condition on that flag then fails closed and the incentive vanishes. When a program stops appearing for Alaska or Hawaii buyers specifically, this is the usual cause.
- A `FEDERAL_EXTENDED` row pointing at a deleted/missing parent throws (there is an acknowledged `TODO` in the code about handling this more gracefully).
- Guidelines are cached in-process (`cache-manager`, key `incomeGuidelines`, 1-hour TTL) and the cache is explicitly invalidated on every add/edit/delete. A guideline edit therefore takes effect immediately for the pod that made the change and within an hour elsewhere.

### 5.4 What the income-guideline tests tell us about the domain

`src/incentive/income-guideline/tests/` is organized as `federal/<state>/<incentive-slug>.spec.ts` and `custom/<state>/<incentive-slug>.spec.ts`. Each file:

- pins a real incentive by slug (`ca-3CEVehicleRebate`, `wa-instantRebate`, `ca-ladwpChargerRebate`, `ma-selcoVehicleRebate`, `vt-vecVehicleBillCredit`, …),
- loads it from the database via `IncentivesService.getIncentiveBySlug`,
- and drives `IncentivesEngineService.getIncentivesByCarAndLocation` with **boundary-value income tables** — for every household size 1–10, three incomes: one dollar under the threshold, exactly on the threshold, and one dollar over.

The general rules these encode:

- Thresholds are **inclusive**: income *equal to* the limit qualifies (`householdIncome <= threshold`).
- Programs are commonly tiered — e.g. a California rebate pays one amount at ≤200% FPL, a smaller amount at ≤400% FPL, and nothing above; the test tables are named `income_2024_under_200`, `income_equal_200`, `income_over_200`, `income_2024_under_400`, and so on.
- Thresholds are **year-stamped** (`income_2024_*`), because the FPL table is republished annually and the guideline rows must be updated.
- Files suffixed `.expired.ts` (e.g. `federal/wa/wa-instantRebate.expired.ts`) are retained but excluded from the test run — a program that has ended keeps its historical assertions as documentation rather than being deleted.
- Loan type matters independently of income: the same program frequently pays different amounts for `new` vs `used` vehicles.

---

## 6. Shaping the result (`formatIncentiveResponse`)

The engine returns one `IncentiveDetail` per vehicle:

```ts
interface IncentiveDetail {
  vehicleSlug: string;
  incentive_sum: number;
  deferredIncentivesSum: number;
  prePurchaseVehicleIncentiveSum: number;
  vehicleIncentiveSum: number;
  incentives?: IncentiveDisplay[];   // when groupIncentives === false
  incentivesByType?: IncentiveByType[]; // when groupIncentives === true
}
```

### 6.1 The four sums

All four are computed over the *post-adjustment* amounts of matched incentives:

| Field | Definition |
|---|---|
| `incentive_sum` | `(PREPURCHASE + POSTPURCHASE)` **and** `(VEHICLE + CHARGER)`. Excludes perks and environmental. |
| `deferredIncentivesSum` | `POSTPURCHASE` **and** `VEHICLE` — money that arrives after the sale. |
| `prePurchaseVehicleIncentiveSum` | `PREPURCHASE` **and** `VEHICLE` — money available at the transaction. |
| `vehicleIncentiveSum` | `(PREPURCHASE + POSTPURCHASE)` **and** `VEHICLE`. |

`incentive_sum` carries an explicit source comment that it is consumed by EV Life's SaaS customers and must be changed with care.

### 6.2 Grouping

When `groupIncentives` is true (the default on the public routes) the response carries `incentivesByType` instead of a flat list: three buckets — `PREPURCHASE`, `POSTPURCHASE`, `PERK` — each with its own summed `amount` and its incentives ordered by `amount` descending (with `isNonStackable` as a secondary sort key). Note `ENVIRONMENTAL` category incentives are matched by the engine but are **not** placed in any of the three buckets, so they are invisible in grouped mode.

### 6.3 Non-stackable flagging

After matching, the engine collects the slugs of every member of every matched incentive's `nonStackableGroup`, then sets `isNonStackable = true` on any matched incentive whose slug is in that set. It also initializes `selected = false` on everything. Again: **nothing is removed** — the flag is advisory and the consuming UI decides which of a mutually-exclusive set to apply.

### 6.4 Display mapping

`toIncentiveDisplay()` converts the internal `Incentive` to `IncentiveDisplay`: lookup relations collapse to their `.name` strings (`incentiveCategory`, `incentiveProductClass`, `incentiveSource`, `incentiveType`, each defaulting to `''` if the relation wasn't hydrated), links are reduced to `{ link, sortOrder, title }`, child incentives and non-stackable group members are mapped recursively, and the condition tree, `stateId`, and category IDs are dropped.

---

## 7. Human-readable eligibility summaries

Separate from the machine-evaluated rules, each incentive can carry a plain-English summary of its criteria, stored 1:1 in `incentive_summaries` (`criteriaSummary`, plus `highestValue`/`lowestValue` bounding the range of possible awards).

- `EligibilityCriteriaService.upsertEligibilityCriteriaSummary(incentiveId, dto)` (`src/incentive/summary/eligibility-criteria/eligibility-criteria.service.ts`) is a thin Prisma upsert — the summary is *written back* by an external worker, not generated in this service.
- `src/incentive/summary/queue/queue.service.ts` enqueues the generation work: for each incentive it reads `{ id, slug, amount, description, eligibilityCriteria: conditionGrouping }` via `IncentivesService.getIncentiveEligibilitySummaryById` and pushes a `SummarizeEligibilityCriteria` job onto the external cache-manager queue (batches of 5). `addAllEligibilityCriteriaSummariesToQueue()` does this for every currently-active incentive ID.
- New drafts are created with `criteriaSummary: ''`.
- Downstream, the sniffer-differ pipeline reads `incentiveSummary.criteriaSummary` as context when comparing an incentive against its published source page.

So: the condition tree is the source of truth for *matching*; `criteriaSummary` is a derived, human-facing restatement of it and can drift.

---

## 8. Caching

*(Brief — the full data-lifecycle/publishing story is a separate document.)*

`IncentiveCacheService` (`src/incentive/incentive-cache/incentive-cache.service.ts`) is the read path for everything the engine consumes. It caches, in **Redis**:

| Key | Contents |
|---|---|
| `incentive:id:<uuid>` | One fully hydrated `Incentive` — scalars, lookup relations, links, child incentives, non-stackable groups, **and the merged `conditionGrouping` tree** |
| `incentive:byState:<stateId>` | Array of incentive IDs for that state (state `99` = federal). Every state gets an entry, empty ones included, so "no incentives here" is still a cache hit |
| `state:code:<CODE>` | `{ id, code, name }` state lookup |

Behavior worth knowing:

- The cache is warmed on module init (`onModuleInit`) and can be re-warmed under a Redis distributed lock (`incentive-cache:warm:lock`, 60s TTL) so concurrent pods don't stampede.
- **Every miss or Redis error falls back to Prisma** and returns correct data, logging a warning and optionally kicking a background warm. The engine is never blocked by a cold cache — it just gets slower.
- The activity-window filter of §1.4 is applied *after* reading, on both the cache and DB paths, so an incentive that expired since the last warm is still correctly excluded.
- Publishing refreshes the affected key with a hard 3s timeout (`PUBLISH_CACHE_REFRESH_TIMEOUT_MS`); on timeout the key is **deleted** rather than left stale, so reads fall back to the database.
- Separately, `IncomeGuidelineService` uses the in-process `cache-manager` (not Redis) for the income guideline table (§5.3), and the lookup services cache their tables under the keys in `src/incentive/cache-keys.ts`.

---

## 9. Module wiring

`IncentiveModule` (`src/incentive/incentive.module.ts`) registers the entire incentive domain — engine, brain, finder, cache, condition groupings, income guidelines, drafts/publish, sniffer-differ, lookups, metrics, summaries — plus the admin controllers. It imports `CacheModule.register()`, `RedisModule`, `PrismaModule`, `LocationModule`, `ExternalModule`, and `ZodConfigModule`.

It **exports only two providers**: `IncentiveCacheService` and `IncentivesFinderService`. That is the intended blast radius — other modules (notably `ApiModule`) are expected to enter the engine through `IncentivesFinderService.findIncentives()` and nothing else. `IncentivesEngineService` and `IncentivesBrainService` are internal.

---

## 10. Validation against real state programs

`src/incentive/tests/` holds ~115 spec files organized by jurisdiction: one directory per state (`ak`, `al`, `ca`, `co`, `ct`, `de`, `ma`, `md`, `me`, `mn`, `nj`, `nm`, `ny`, `or`, `pa`, `ri`, `va`, `vt`, `wa`) plus `usa/` for federal programs. These are **integration tests against the real incentive database**, not unit tests with mocked data: `incentive-test-services.ts` builds a Nest testing module wired to the actual `PrismaModule` and `RedisModule`, and each spec loads its subject by slug through `IncentivesService.getIncentiveBySlug`.

The pattern in each file is: take `defaultCustomerAndVehicleData` (an all-zeros/empty baseline `CustomerPovertyVehicleData`), override exactly the facts under test, call `IncentivesBrainService.calculateAvailableIncentives([incentive], facts)`, and assert on the number of returned incentives and/or the resulting `amount`.

Two representative examples:

- **`usa/usa-chargerCredit.spec.ts`** (federal EVSE tax credit) asserts that `fuel_type` of `PHEV` and `BEV` qualify while `FCEV` does not — a pure vehicle-attribute gate on a federal program.
- **`ca/ca-hov.spec.ts`** (California HOV decal, a `PERK`) asserts the incentive matches when `state: 'CA'` and does not when `state: 'NV'` — the state gate expressed as a condition rather than relying only on the `stateId` candidate filter.

The California directory alone has ~35 files, which is a good picture of the domain's real shape: a single state can carry dozens of independently-administered programs from utilities (`ca-ladwpChargerRebate`, `ca-smudDiscountedRate`, `ca-pgeDiscountedRate`), air quality districts (`ca-baaqmdCC4A`, `ca-scaqmdReplaceYourRide`, `ca-avaqmdRebate`), municipalities (`ca-sacramentoParking`, `ca-santaMonicaChargerRebate`), and the state itself (`ca-hov`, `ca-fasTrak`) — each with its own eligibility rules, income tiers, and geographic scoping by county, city, air-quality district, or utility.

---

## 11. Debugging checklist: "why did/didn't this vehicle qualify for X?"

Work down this list in order — it mirrors the pipeline:

1. **Is the incentive live?** `isPublished === true`, `isDeleted === false`, and today falls inside `effectiveOn`…`effectiveUntil`/`expirationDate` (§1.4). An unpublished or expired incentive never reaches the engine.
2. **Is it in scope for the state?** The candidate set is `stateId === <buyer's state>` OR `stateId === 99`. A program filed under the wrong state is invisible.
3. **Is the request a lease buyout?** `loanType === 'lease-buyout'` returns zero incentives for the entire request (§4.3).
4. **Does the incentive have a condition tree at all?** No root grouping → never returned (§4.3, step 2).
5. **Is any `INCENTIVE_HIDE` condition passing?** A single passing hide rule disqualifies the incentive outright.
6. **Are any referenced facts null or missing?** Check each condition's `sourceField` against the assembled fact object (§3.3). A null fact skips the rule, and in an `AND` group that means the group fails (§4.4a). Nullable trim fields — `grossVehicleWeightRating`, `mpg`, `batterySizeKwh`, `electricRangeInMilesEpa` — and empty `utility`/`airQualityDistrict` strings from the caller are the usual culprits.
7. **Are the values matching case-exactly?** Fact keys are case-insensitive; fact **values** are not. `"CA"` ≠ `"ca"`, `"BEV"` ≠ `"bev"`, and county/utility/AQD names must match the stored strings exactly.
8. **Is the value type right?** A numeric comparison stored with `valueType: STRING` compares strings lexicographically. MSRP caps mis-typed as `STRING` are a classic bug.
9. **Income gate:** does the expected `<guideline>_consideredImpoverished` fact exist, and is it the value you expect for this `householdIncome`/`householdSize`/state (§5)? Remember thresholds are inclusive, and Alaska/Hawaii use different base tables.
10. **Wrong amount rather than wrong presence?** Sum the `outcomeValue`s of all passing `INCENTIVE_AMOUNT_INCREASE`/`INCENTIVE_AMOUNT_DECREASE` conditions and clamp at 0 (§4.5). If a tier didn't apply, check whether the tier lives in an `OR` group — only the first passing rule's event survives there (§4.4b).
11. **Present in the flat list but missing from the grouped response?** `ENVIRONMENTAL`-category incentives are omitted from `incentivesByType` (§6.2).
12. **Stale data?** The engine reads from Redis. If an admin just published a change, confirm the `incentive:id:<uuid>` key was refreshed (or deleted, which forces a DB read) — see §8.

---

## Related documents

- [00-overview-and-conventions.md](00-overview-and-conventions.md) — auth, versioning, response envelope, API surfaces.
- The public incentives-finder endpoints (`incentives-finder-by-trim`, `incentives-finder-with-climate`) — request/response contracts.
- The incentive data lifecycle document — drafts, review status, publishing, change log, sniffer-differ.
