import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import frontmatter as fm

from support_assistant.schemas import DocumentMetadata


@dataclass
class ParsedNote:
    metadata: DocumentMetadata
    content: str


def _normalize_tag(tag: str) -> str:
    """Strip a leading '#' and surrounding whitespace; keep everything else."""
    return tag.strip().lstrip("#")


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
        m = re.match(r"^(#{1,6})\s+(.+)$", line)
        if m:
            headings.append(m.group(2).strip())
    return headings


def parse_note(path: Path) -> ParsedNote:
    raw = path.read_text(encoding="utf-8")
    post = fm.loads(raw)

    fm_data = dict(post.metadata)               # the full raw payload, schema-open
    title = str(fm_data.get("title") or path.stem)
    tags = _tags_from_frontmatter(fm_data.get("tags"))
    modified = datetime.fromtimestamp(path.stat().st_mtime)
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