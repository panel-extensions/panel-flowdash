import re
import textwrap
from pathlib import Path

ROOT = Path(__file__).parents[2]


# Blocks may be indented, inside a tab or a card, and end at a fence of the same indent.
_BLOCK = re.compile(
    r"^(?P<indent>[ \t]*)```(?P<lang>\w+)(?P<info>[^\n]*)\n(?P<code>.*?)^(?P=indent)```",
    re.S | re.M,
)


_TITLE = re.compile(r'title="(?P<title>[^"]+)"')


_FILE_COMMENT = re.compile(r"#\s*(?P<title>[\w/]+\.py)\s*$")


def code_blocks(page: Path, lang: str = "python") -> list[tuple[str | None, str]]:
    """Return ``(title, code)`` for each block, titled by its ``title=`` or a leading file comment."""
    blocks = []
    for match in _BLOCK.finditer(page.read_text(encoding="utf-8")):
        if match["lang"] != lang:
            continue
        code = textwrap.dedent(match["code"])
        title = _TITLE.search(match["info"])
        if title is None:
            title = _FILE_COMMENT.match(code.splitlines()[0]) if code.strip() else None
        blocks.append((title["title"] if title else None, code))
    return blocks


def snippets(page: Path) -> list[str]:
    """Return the blocks that are not modules of a project, in page order."""
    return [code for title, code in code_blocks(page) if title is None or "/" not in title]


def run(code: str, namespace: dict | None = None) -> dict:
    namespace = {"__name__": "docs_example"} if namespace is None else namespace
    exec(compile(code, "<docs>", "exec"), namespace)
    return namespace
