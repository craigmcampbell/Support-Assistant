---
description: Implement from a plan (pass .plan.md path as argument)
---

Read the plan at $ARGUMENTS. Open `AGENTS.md` and `docs/vault-conventions.md` and treat them as binding for commands, module wiring, and conventions.

Work from the **Progress** section: start at the **first unchecked** task and implement in order. Keep changes scoped to what the plan requires.

After meaningful progress, run the checks the plan or `AGENTS.md` call for — default **`task check`** (mypy + ruff + pytest), or the smallest subset that validates your edits (`task typecheck`, `task lint`, `task test`). Fix failures you introduce.

When you finish a task (or pause the build), update that plan’s Progress yourself (checkboxes + **append-only** dated session per `AGENTS.md`), or tell the user to run `/update-progress` with the same plan path. Never delete or rewrite older session entries.
