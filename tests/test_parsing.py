"""Parser unit tests.

Hermetic: no real vault — every note is written to pytest's tmp_path.
"""
from pathlib import Path

import pytest

from support_assistant.parsing import (
    _normalize_tag,
    _tags_from_frontmatter,
    extract_headings,
    parse_note,
)

# --------------------------------------------------------------------------
# Layer 1: pure functions (table-driven, no disk I/O)
# --------------------------------------------------------------------------

class TestExtractHeadings:
    def test_ignores_fence_delimiters_but_keeps_outer_headings(self) -> None:
        body = (
            "## Real Heading\n"
            "```python\n"
            "# Not a heading\n"
            "### Also not a heading\n"
            "```\n"
            "### After Fence\n"
        )
        assert extract_headings(body) == ["Real Heading", "After Fence"]

    def test_handles_nested_levels(self) -> None:
        assert extract_headings("## A\n### B\n#### C\n") == ["A", "B", "C"]

    def test_code_fence_without_content_inside_is_ignored(self) -> None:
        # the ``` toggle should not fall over on a fence that opens+closes with no body
        body = "## A\n```\n```\n### B\n"
        assert extract_headings(body) == ["A", "B"]

    def test_skips_h1_title_and_levels_beyond_ceiling(self) -> None:
        body = "# Title\n## A\n###### TooDeep\n### B\n"
        assert extract_headings(body) == ["A", "B"]


class TestNormalizeTag:
    @pytest.mark.parametrize(
        "raw, expected",
        [
            ("go", "go"),
            ("#go", "go"),
            ("##go", "#go"),  # exactly one leading # is stripped
            ("  #go  ", "go"),  # surrounding whitespace + single leading #
            ("health-log", "health-log"),  # dashed tags preserved
        ],
    )
    def test_normalizes(self, raw: str, expected: str) -> None:
        assert _normalize_tag(raw) == expected


class TestTagsFromFrontmatter:
    @pytest.mark.parametrize(
        "raw, expected",
        [
            (["go", "#dev"], ["go", "dev"]),        # flow list, mixed prefix
            ("go", ["go"]),                          # scalar -> singleton
            (["health-log"], ["health-log"]),        # dashes kept
            (None, []),                              # no tags key
            ([], []),                                # empty list
        ],
    )
    def test_handles_shapes(self, raw: object, expected: list[str]) -> None:
        assert _tags_from_frontmatter(raw) == expected

# --------------------------------------------------------------------------
# Layer 2: parse_note against temp files
# --------------------------------------------------------------------------

def test_parse_note_with_frontmatter(tmp_path: Path) -> None:
    note = tmp_path / "rich.md"
    note.write_text(
        "---\n"
        "type:\n  - book-series\n"
        "area: finance\n"
        "---\n"
        "## Section\n"
        "body text [[wikilink]]\n",
        encoding="utf-8",
    )
    n = parse_note(note)
    assert n.metadata.path == str(note)
    assert n.metadata.title == "rich"                        # no title key -> filename stem
    assert n.metadata.tags == []
    assert n.metadata.frontmatter["area"] == "finance"
    assert n.metadata.headings == ["Section"]
    assert "[[wikilink]]" in n.content                       # wikilinks preserved verbatim


def test_parse_note_without_frontmatter(tmp_path: Path) -> None:
    note = tmp_path / "bare.md"
    note.write_text("## Title\ncontent\n", encoding="utf-8")
    n = parse_note(note)
    assert n.metadata.frontmatter == {}                     # empty, not None
    assert n.metadata.title == "bare"


def test_parse_note_title_prefers_frontmatter(tmp_path: Path) -> None:
    note = tmp_path / "note.md"
    note.write_text("---\ntitle: Real Title\n---\n## X\n", encoding="utf-8")
    assert parse_note(note).metadata.title == "Real Title"


def test_parse_note_tags_double_colon_variant(tmp_path: Path) -> None:
    note = tmp_path / "tags.md"
    note.write_text(
        "---\n"
        "tags:: #go\n"
        "area: finance\n"
        "---\n"
        "## Section\n"
        "body\n",
        encoding="utf-8",
    )
    n = parse_note(note)
    assert n.metadata.tags == ["go"]
    assert n.metadata.frontmatter["area"] == "finance"  # other keys still parsed


def test_parse_note_tags_double_colon_multiple(tmp_path: Path) -> None:
    note = tmp_path / "tags.md"
    note.write_text(
        "---\n"
        "tags:: #development #go\n"
        "---\n"
        "## Section\n",
        encoding="utf-8",
    )
    assert parse_note(note).metadata.tags == ["development", "go"]


def test_parse_note_block_list_tags(tmp_path: Path) -> None:
    note = tmp_path / "tags.md"
    note.write_text(
        "---\n"
        "tags:\n"
        "  - go\n"
        "  - health-log\n"
        "---\n"
        "## Section\n",
        encoding="utf-8",
    )
    assert parse_note(note).metadata.tags == ["go", "health-log"]


def test_parse_note_hashtag_prefixed_tags_via_frontmatter(tmp_path: Path) -> None:
    note = tmp_path / "tags.md"
    note.write_text(
        "---\n"
        'tags: "#go"\n'
        "---\n"
        "## Section\n",
        encoding="utf-8",
    )
    assert parse_note(note).metadata.tags == ["go"]


def test_parse_note_title_from_filename_with_spaces(tmp_path: Path) -> None:
    note = tmp_path / "API-Docs Overview.md"
    note.write_text("## Section\ncontent\n", encoding="utf-8")
    n = parse_note(note)
    assert n.metadata.title == "API-Docs Overview"
    assert n.metadata.path == str(note)