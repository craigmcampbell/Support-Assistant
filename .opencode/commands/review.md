---
description: Read-only code review via the review agent (pass paths, PR scope, or topic)
agent: review
---

Run a **read-only** review against **support-assistant** (FastAPI / RAG / Python).

Primary scope from command arguments (paths, branch, or short summary—may be empty): $ARGUMENTS

Scope rules:

- If the user supplied arguments after the command, focus on those paths, files, or the described change/PR.
- Otherwise, ask what to review; do not guess the whole repo.

Follow `AGENTS.md` and the review agent output format (blocker / major / minor / nit, locations first, suggested fixes after). If there is nothing substantive to flag, say so briefly.
