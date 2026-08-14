"""Print structured notes from the vault — Week 1 definition-of-done tool.

Usage:
    uv run python scripts/inspect_vault.py [path]
If no path is given, uses VAULT_PATH from settings (default: test_vault).
"""
import sys
from pathlib import Path

from support_assistant.config import get_settings
from support_assistant.parsing import parse_note


def main(vault: Path) -> None:
    notes = sorted(vault.rglob("*.md"))
    print(f"== {len(notes)} notes under {vault} ==")
    for note in notes:
        n = parse_note(note)
        m = n.metadata
        print(f"\n[{m.path}]")
        print(f"  title       : {m.title!r}")
        print(f"  tags        : {m.tags}")
        print(f"  headings    : {m.headings}")
        print(f"  frontmatter : {m.frontmatter}")
        print(f"  body chars  : {len(n.content)}")


if __name__ == "__main__":
    vault = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(get_settings().vault_path)
    main(vault)