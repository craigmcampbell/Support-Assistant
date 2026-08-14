# Plan: \<feature name\>

> Companion to `docs/specs/<name>.md`. Naming: `docs/specs/<name>.plan.md`.

## Overview

What we’re building and why (2–5 sentences). Call out stack touchpoints: FastAPI routes/schemas, vault ingest/chunking, Chroma, OpenRouter, settings/env.

## Files to Change

| Path | Change |
| --- | --- |
| `src/support_assistant/...` | … |
| `tests/...` | … |
| `docs/...` | … |

## Task Breakdown

Ordered, implementable slices. Prefer: types/schemas → pure logic → API wiring → tests → docs.

1. …
2. …
3. …

## Progress

- [ ] Task 1: …
- [ ] Task 2: …
- [ ] Task 3: …

### Sessions

<!-- Append-only. Never rewrite or delete older entries. -->

#### YYYY-MM-DD

- Created plan from spec.
- …

## Decision Log

<!-- Append-only dated entries. -->

### YYYY-MM-DD

- Decision: …
- Rationale: …
- Alternatives considered: …

## Verification

Default gate: `task check` (mypy + ruff + pytest).

Additional checks for this plan (if any):

- [ ] …
- [ ] Manual: …

## Notes / Risks

- Vault conventions: see `docs/vault-conventions.md` §8.
- Review bar: see `AGENTS.md`.
- …
