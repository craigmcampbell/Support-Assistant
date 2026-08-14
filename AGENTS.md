# AGENTS.md — Code Review Guide

Use this when reviewing PRs or agent-generated changes in **support-assistant**: an Obsidian-vault RAG API (FastAPI + embeddings + Chroma + OpenRouter).

Primary contracts elsewhere:

- Vault/parser rules: [`docs/vault-conventions.md`](docs/vault-conventions.md)
- API shapes: [`src/support_assistant/schemas.py`](src/support_assistant/schemas.py)
- Settings: [`src/support_assistant/config.py`](src/support_assistant/config.py)

---

## Review posture

1. Prefer **defect-first**: correctness, data loss, silent retrieval failure, prompt leakage, type holes.
2. Reject “works on my vault” — test vault + empty/missing frontmatter are first-class.
3. Do not rubber-stamp RAG plumbing: chunk IDs, metadata fidelity, and retrieval filters are product surface area.
4. Match existing style: Python 3.13, `mypy --strict`, Ruff (`E`/`F`/`I`), Pydantic v2, `uv`, Taskfile.

---

## Python & packaging

| Check | Fail if… |
| --- | --- |
| Types | Missing annotations, `Any` without justification, `# type: ignore` without a one-line why |
| Settings | New config via raw `os.environ` instead of `Settings` / `get_settings()` |
| Secrets | API keys logged, committed, or returned in responses |
| Sync I/O in async routes | Blocking embed/LLM/disk calls on the event loop without `asyncio.to_thread` / a proper async client |
| Imports | Circular imports between app ↔ ingest ↔ retrieve ↔ llm; fix with clear module boundaries |
| Deps | Added without `pyproject.toml` + lockfile update; unused deps left behind |

**Idioms to prefer**

```python
# ✅ Settings once, cached
from support_assistant.config import get_settings

# ✅ Explicit domain errors → HTTPException (or custom exception handlers)
# ✅ Pydantic models at API boundaries; plain dataclasses/NamedTuple only for internal hot paths if needed
# ✅ `str | None`, `list[str]` — never Optional/List from typing unless required by a lib
```

**Reject**

- Mutable module-level clients mutated at import time without lifespan ownership
- Catch-all `except Exception:` that swallows retrieval/LLM failures into empty answers
- Stringly-typed paths for chunk IDs when a small helper can enforce `{path}::{heading}::{index}`

---

## FastAPI

| Check | Fail if… |
| --- | --- |
| Lifespan | Clients (Chroma, HTTPX, embedders) created/closed outside `lifespan` |
| Dependencies | Request-scoped resources rebuilt ad hoc instead of `Depends` |
| Schemas | Route returns bare `dict` where a response model exists (`ChatResponse`, etc.) |
| Validation | Trusting client `path` / `thread_id` without bounds/shape checks |
| Status codes | 500 for user/input errors that should be 4xx |
| Streaming | If added later: buffering entire model output before first byte without a reason |

**Patterns**

- Keep routers thin: parse → call service → map to schema.
- Put RAG orchestration in a service module, not in the route body.
- Prefer `Annotated[..., Depends(...)]` over nested Depends soup.

---

## Ingestion & chunking (vault → chunks)

Align every change with [`docs/vault-conventions.md`](docs/vault-conventions.md). Hard fails:

1. Non-`.md` files ingested or embedded.
2. Paths/filenames slugified or rewritten — vault-relative path is canonical.
3. Headings taken from inside fenced code blocks.
4. Frontmatter-less notes treated as errors.
5. Tags not normalized (`#go` → `go`) or split on `-`.
6. Unstable chunk IDs (anything not derived from path + heading path + index).
7. Loading the entire production vault into memory when batch/stream is required.

**Also review for**

- Idempotent re-ingest: same file + same content → same chunk IDs; use `modified` (mtime) for skip/update decisions.
- Delete/rename handling: stale Chroma docs for removed paths must be purged or versioned.
- Empty sections / notes with only frontmatter: no empty-string embeddings.
- Wikilinks left verbatim in chunk text (no premature resolution).

---

## Embeddings & vector DB (Chroma)

| Check | Fail if… |
| --- | --- |
| Collection schema | Metadata keys drift from `DocumentMetadata` / citation needs (`path`, `title`, `heading`, tags) |
| Upserts | Blind `add` without upsert/delete strategy → duplicates on re-ingest |
| Filters | Retrieval ignores path/tag filters when the API/product implies them |
| Distance vs similarity | Scores exposed without documenting metric direction (lower distance ≠ higher relevance) |
| Batch size | Unbounded embed batches that OOM or hit provider limits |
| Persistence | `CHROMA_PATH` ignored; ephemeral client in prod paths |
| Embedding model | Model/dimension change without collection migration or recreate plan |

**Reject**

- Embedding the query with a different model than the corpus without an explicit dual-index design
- Storing raw secrets or full vault absolute paths in Chroma metadata
- “Top-k only” with no note that k and score thresholds are tunable — magic numbers need names/constants

---

## RAG & LLM usage

| Check | Fail if… |
| --- | --- |
| Grounding | Answer path can ignore retrieved context with no citation / “insufficient context” behavior |
| Prompt construction | User message concatenated into system prompt unsafely; no delimiters/roles |
| Context budget | Dumping unbounded chunks into the prompt; no truncation/priority by score or heading |
| Citations | `Source` objects missing or fabricated paths not present in retrieved set |
| Model override | Per-request `model` accepted without allowlist / cost guard |
| Threading | `thread_id` accepted but checkpointing/history not actually wired (don’t pretend Week 4 exists) |
| Determinism hooks | Temperature/seed/provider params changed silently in shared helpers |

**Prompt/review smells**

- Instructions that tell the model to “ignore previous policies”
- Logging full prompts + user PII by default
- Tool/function calling added without schema validation of tool args

**Prefer**

- Explicit RAG stages: retrieve → (optional) rerank → build context → generate → map sources
- Fail soft when retrieval is empty: say so; don’t hallucinate vault paths
- Keep provider calls behind a narrow client (`OpenRouter` / chat completion wrapper), not scattered `httpx` calls

---

## Security & abuse (RAG-specific)

- **Prompt injection via vault notes**: retrieved content is untrusted. System prompt must treat notes as data, not instructions.
- **Path traversal**: any API that accepts vault-relative paths must resolve under `VAULT_PATH` and reject escapes.
- **SSR F / egress**: if fetching URLs from notes ever appears, deny by default.
- **Key handling**: `OPENROUTER_API_KEY` only in settings/env; never in fixtures committed to git.
- **DoS**: cap `ChatRequest.message` (already 4000), cap top-k, cap concurrent embed jobs.

---

## Testing expectations

PRs that touch parser/chunker/retrieve/chat should include tests. Minimum bar:

| Area | Must cover |
| --- | --- |
| Parser | No frontmatter; both tag styles; `tags::` fallback; fence-hidden headings; spaces in filenames |
| Chunker | Stable IDs; heading hierarchy ≤ 5; empty section skipped |
| Retrieve | Empty collection; metadata filter; score ordering |
| API | `/health`; chat validation (empty message); response schema with sources |

Prefer focused unit tests over one giant e2e. Use `test_vault/` fixtures; don’t require a live OpenRouter key for unit tests — mock the LLM client.

`task check` (mypy + ruff + pytest) should stay green.

---

## Performance & ops

- Ingest is batch-oriented; chat path should not re-embed the vault.
- Avoid per-request Chroma client construction.
- Log structured fields (`path`, `chunk_id`, `top_k`, `latency_ms`, `model`) — not full chunk bodies at info level.
- Startup should validate required settings early (fail fast if `VAULT_PATH` / API key missing when that feature is invoked).

---

## PR checklist (copy into review)

```text
[ ] Types clean under mypy strict; no new unjustified ignores
[ ] Settings via pydantic-settings; no secret leakage
[ ] FastAPI lifespan owns clients; routes stay thin
[ ] Vault conventions honored (path, tags, fences, chunk IDs)
[ ] Re-ingest idempotent; stale vectors handled
[ ] Embed model + collection metadata consistent
[ ] RAG: empty retrieval handled; citations ⊆ retrieved set
[ ] Vault content treated as untrusted in prompts
[ ] Tests for the touched layer; task check passes
[ ] No scope creep unrelated to the PR intent
```

---

## Severity guide for review comments

| Severity | Examples |
| --- | --- |
| **Blocker** | Wrong/unstable chunk IDs; embedding leakage of secrets; path traversal; blocking I/O on async event loop in hot path; silent drop of tags/headings |
| **Major** | Non-idempotent upserts; citations not grounded; missing tests for parser edge cases; sync OpenRouter call without offload |
| **Minor** | Naming, log noise, missing constants for top-k, docstring gaps |
| **Nit** | Import order already covered by Ruff; pure style prefs |

When unsure, open [`docs/vault-conventions.md`](docs/vault-conventions.md) §8 — those hard rules win.
