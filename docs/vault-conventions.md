# Vault Conventions — Parser Specification

**Purpose:** this is the contract the ingestion parser (Weeks 1 & 3) must satisfy.
Design your parser and its unit tests from THIS document, not from a generic markdown spec.

---

## 1. File scope (what gets ingested)

- **Source of truth:** `.md` files only.
- **Files to skip (non-markdown):** images (`.png`, etc.), PDFs, Obsidian Canvas (`.canvas`),
  Excalidraw drawings (`.excalidraw`), and Obsidian Base artifacts.
- **Obsidian Bases:** folder-based database views — the *markdown inside* them is regular
  notes and must be ingested; non-`.md` artifacts inside them are skipped.
- **Scale:** test vault = 12 notes; production vault = significantly more. The parser must
  not assume the whole corpus fits in memory (batch/stream during ingestion, Week 5).

## 2. Folder structure

- Currently 2 levels deep; **ceiling confirmed at 5** (user-stated current max).
  It is a *stated ceiling*, not an architectural limit — never hardcode depth below 5.
- The vault-relative `path` is the canonical locator for every note and all derived ids.

## 3. Filenames

- May contain **dashes, spaces, and Proper Cased words** (e.g. `API-Docs Overview.md`).
- **Do NOT slugify at ingest.** Preserve the original filename/path as source-of-truth
  metadata. Any slug/URL concerns are downstream concerns, not parser concerns.
- Stable chunk/document ids MUST be derived from the path and collision-free under all
  filename rules above (e.g. `vault-relative/path.md::heading::index`).

## 4. Frontmatter (YAML properties)

- Frontmatter is standard **YAML properties**; no other metadata syntax is used in the vault.
- **Title rule:** notes do NOT use an H1 (`#`) in the body as the title.
  Resolve title as: frontmatter `title` field if present, otherwise derive from filename.

### Tags — two canonical styles, BOTH must parse

```yaml
# Style A — flow list
tags: [go, excalidraw]

# Style B — block list
tags:
  - go
  - health-log

tags:: variant (CONFIRMED inside frontmatter)
```

- `tags:: #go` (13×), `tags:: #development #go` (1×) appear **inside the frontmatter block**.  
    This is non-standard YAML — validate whether `python-frontmatter` (PyYAML) parses those  
    notes cleanly. If it errors (likely) or silently drops `tags`, implement a **lenient  
    fallback**: after YAML parse, extraction via regex `^tags::?\s*(.*)$` per frontmatter line,  
    splitting values on whitespace, stripping a leading `#` from each.
- Tag values may be bare (`go`) or hashtag-prefixed (`#go`) — normalize by stripping a  
    leading `#`. Tags may contain dashes (`health-log`) and other characters; keep them as  
    opaque strings — do NOT split on `-`.

### Frontmatter is OPTIONAL

- Notes without a `---` block exist and must parse cleanly (bare note → derive everything,  
    empty `tags`, empty `headings`).

## 5. Body conventions

- **Heading-aware chunking is the goal (Week 3):** section boundaries must respect the  
    heading hierarchy (`##`, `###`, ...). Heading ceiling: 5 (consistent with folders).
- **Fence-aware parsing:** a line like `# not-a-heading` inside a fenced code block is  
    CODE, not a heading. The heading scanner must track ``` fences.
- **Wikilinks (CONFIRMED pattern):** aliases primary — `[[note|display text]]` — with  
    occasional section links — `[[note#section]]`.
    - Week 1 parser: preserve wikilinks **verbatim** inside body text; do not resolve.
    - Week 3 chunker: keep them as raw text within chunk content; resolution (if any) is a  
        later concern — note that section links may influence chunk boundaries if ever resolved.

## 6. Derived model mapping (what the parser must produce)
| Model (schemas.py)          | Populated from                                                     |
| --------------------------- | ------------------------------------------------------------------ |
| `DocumentMetadata.path`     | vault-relative path, raw (no slugify)                              |
| `DocumentMetadata.title`    | frontmatter `title` → else filename-derived                        |
| `DocumentMetadata.tags`     | frontmatter tags (both styles + `tags::` fallback), `#` normalized |
| `DocumentMetadata.modified` | file mtime                                                         |
| `DocumentMetadata.headings` | fence-aware heading scan, hierarchy preserved                      |
| `Chunk.id`                  | `{path}::{heading-path}::{index}` — stable, collision-free         |
| `Chunk.text`                | section body text                                                  |
| `Chunk.metadata`            | `DocumentMetadata` for the source note                             |
## 7. Known unknowns (non-blocking)

- A `1013` value appeared in a tag-inventory grep output; source unidentified. Treat as  
    noise unless it reappears — not a parser requirement.

## 8. Hard rules (if in doubt, this wins)

1. Non-`.md` files are never embedded or parsed.
2. Depth (folders, headings) ceiling is 5 — never hardcoded below that.
3. Paths/filenames are preserved verbatim.
4. Frontmatter absence is a supported case, not an error.
5. `tags` normalization = strip leading `#`; keep everything else.
6. Code-fence content never contributes headings.
7. Wikilinks are preserved verbatim in text (no resolution in Week 1).

## 9. Note → Chunks mapping
- Each note's DocumentMetadata is shared by all its chunks (same path, title, tags, frontmatter).
- A chunk = one section (a heading and the content between it and the next heading, or a heading and the tail of a note with no sub-headings).
- Chunk.id = {path.mem}::{heading_path}::{index} where index disambiguates multiple chunks under the same section.
- No-H1 rule holds: sections start at ## (per your conventions), so the first heading in a chunk is the first ##/deeper, never a title #.
- Fence + heading rules from Section 5 apply identically (the in_fence trick from Task 6 carries over).
