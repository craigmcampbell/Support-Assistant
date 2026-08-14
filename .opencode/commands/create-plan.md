---
description: Create a plan doc from a spec (pass spec path as argument)
---

Read the spec file at $ARGUMENTS.

Write the companion plan under `docs/specs/` using this repo’s naming: if the spec is `docs/specs/<name>.md`, the plan is `docs/specs/<name>.plan.md` (same `<name>`, add `.plan` before `.md`). Create `docs/specs/` if missing.

In the plan doc: follow `docs/specs/plan-template.md` if it exists; otherwise use Overview / Files to Change / Task Breakdown / Progress / Decision Log. Initialize Progress with every task **unchecked** and add a **dated session entry for today** in the Decision Log summarizing decisions.

Ground tasks in this stack: Python 3.13, FastAPI, pydantic-settings, vault parsing (`docs/vault-conventions.md`), Chroma, OpenRouter, `uv` / Taskfile (`task check`). Prefer concrete file paths under `src/support_assistant/` and tests under `tests/` using `test_vault/` fixtures.

Do not implement product code in this step unless the spec explicitly asks for it — focus on the plan document.
