import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import frontmatter as fm

from support_assistant.schemas import DocumentMetadata

_TAGS_FALLBACK_RE = re.compile(r"^tags::\s*(.*)$")
_FRONTMATTER_RE = re.compile(r"^---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", re.DOTALL)


@dataclass
class ParsedNote:
    metadata: DocumentMetadata
    content: str


def _normalize_tag(tag: str) -> str:
    """Strip a single leading '#' and surrounding whitespace; keep everything else."""
    tag = tag.strip()
    return tag[1:] if tag.startswith("#") else tag


def _frontmatter_block(raw: str) -> str:
    """Return the raw YAML block between the opening and closing `---`, or ''."""
    m = _FRONTMATTER_RE.match(raw)
    return m.group(1) if m else ""


def _tags_from_fallback(raw: str) -> list[str]:
    """Recover the non-standard `tags:: #a #b` variant (vault-conventions.md §4).

    `tags:: #go` (13×) and `tags:: #development #go` (1×) appear inside the
    frontmatter block. PyYAML parses them as a key literally named `tags:` with a
    `None` value, silently dropping the tags. Split each such line on whitespace
    and normalize each token. Standard YAML forms are handled separately by
    `_tags_from_frontmatter`.
    """
    tags: list[str] = []
    for line in raw.splitlines():
        m = _TAGS_FALLBACK_RE.match(line)
        if not m:
            continue
        rest = m.group(1).strip()
        if rest:
            tags.extend(_normalize_tag(token) for token in rest.split())
    return tags


def _tags_from_frontmatter(value: object) -> list[str]:
    """Handle flow list, block list, scalar, and hashtag-prefixed values."""
    if value is None:
        return []
    if isinstance(value, str):  # e.g. tags: go
        items: list[object] = [value]
    elif isinstance(value, list):
        items = value
    else:
        items = [value]
    return [_normalize_tag(str(t)) for t in items]


def extract_headings(body: str) -> list[str]:
    """Fence-aware heading scan: headings inside ``` blocks are code, not sections."""
    headings: list[str] = []
    in_fence = False
    for line in body.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = re.match(r"^(#{2,5})\s+(.+)$", line)
        if m:
            headings.append(m.group(2).strip())
    return headings


def parse_note(path: Path) -> ParsedNote:
    raw = path.read_text(encoding="utf-8")
    post = fm.loads(raw)

    fm_data = dict(post.metadata)               # the full raw payload, schema-open
    title = str(fm_data.get("title") or path.stem)
    tags = _tags_from_frontmatter(fm_data.get("tags"))
    tags.extend(_tags_from_fallback(_frontmatter_block(raw)))
    tags = list(dict.fromkeys(tags))
    modified = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    headings = extract_headings(post.content)

    metadata = DocumentMetadata(
        path=str(path),
        title=title,
        tags=tags,
        modified=modified,
        headings=headings,
        frontmatter=fm_data,                    # nothing lost, nothing hardcoded
    )
    return ParsedNote(metadata=metadata, content=post.content)