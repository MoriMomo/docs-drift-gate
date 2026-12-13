"""Markdown parsing and validation shared by the scanner and the finish gate."""

from __future__ import annotations

import ast
import re
import textwrap
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

# Scanned code may contain odd escapes; that isn't this tool's business.
warnings.filterwarnings("ignore", category=SyntaxWarning)

PYTHON_LANGS = {"python", "py", "python3", "pycon"}

# A fence may sit inside a list item or a blockquote.
_FENCE_OPEN = re.compile(r"^((?:\s|>|[-*+]\s|\d+[.)]\s)*)(`{3,}|~{3,})\s*(.*)$")
_CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)|<code>(.+?)</code>")
_LINK = re.compile(r"!?\[[^\]]*\]\((<[^>]*>|[^)\s]+)(?:\s+(?:\"[^\"]*\"|'[^']*'))?\)")
_NOT_A_FILE = re.compile(r"^(?:#|//|[A-Za-z][A-Za-z0-9+.-]*:)|[{}]")
# `../../issues` in a README is a working GitHub link, not a file.
_GITHUB_PAGE = re.compile(
    r"^(?:\.\./)+(?:issues|pulls?|wiki|releases|actions|discussions|security|compare|tree|blob|commits?)(?:/|$)"
)
# Changelogs and migration guides mention removed names on purpose.
_HISTORY = re.compile(
    r"(?:change[-_ ]?(?:log|s)|history|news|release[-_ ]?notes?|releases|whats?[-_ ]?new|migrat\w*|upgrad\w*)\b", re.I
)
# These build the docs into a website with its own URLs.
_SITE_CONFIGS = (
    "mkdocs.yml", "mkdocs.yaml", "docusaurus.config.js", "docusaurus.config.ts", "docs/conf.py", "docs/.vitepress",
    "_config.yml", "docs/_config.yml", "book.toml", "docs/book.toml", "astro.config.mjs",
)
_PERCENT = re.compile(r"(?:%[0-9A-Fa-f]{2})+")


@dataclass
class Fence:
    lang: str
    start: int  # line number of the first line inside the fence
    lines: list[str] = field(default_factory=list)
    closed: bool = False

    @property
    def first_line(self) -> str:
        return next((ln.strip()[:80] for ln in self.lines if ln.strip()), self.lang or "code")


def is_history(rel_path: str) -> bool:
    return _HISTORY.match(Path(rel_path).stem) is not None


def split_markdown(text: str) -> tuple[list[tuple[int, str]], list[Fence]]:
    """Split a document into numbered prose lines and fenced code blocks."""
    prose: list[tuple[int, str]] = []
    fences: list[Fence] = []
    current: Fence | None = None
    marker = ""
    quoted = False

    for number, line in enumerate(text.splitlines(), start=1):
        if current is None:
            match = _FENCE_OPEN.match(line)
            if match and not (match.group(2)[0] == "`" and "`" in match.group(3)):
                marker = match.group(2)
                quoted = ">" in match.group(1)
                lang = re.search(r"[A-Za-z0-9_+-]+", match.group(3))
                current = Fence(lang.group(0).lower() if lang else "", number + 1)
                fences.append(current)
            else:
                prose.append((number, line))
            continue
        bare = line.strip().lstrip("> ") if quoted else line.strip()
        if len(bare) >= len(marker) and set(bare) == {marker[0]}:
            current.closed = True
            current = None
        else:
            current.lines.append(re.sub(r"^\s*>\s?", "", line) if quoted else line)
    return prose, fences


def code_spans(line: str) -> list[str]:
    return [(m.group(2) or m.group(3)).strip() for m in _CODE_SPAN.finditer(line)]


def strip_code_spans(line: str) -> str:
    return _CODE_SPAN.sub(" ", line)


def parse_python_fence(fence: Fence) -> tuple[ast.Module | None, SyntaxError | None]:
    """Parse a Python example, accepting doctest prompts, IPython magics and `...` for omitted code."""
    lines = textwrap.dedent("\n".join(fence.lines)).split("\n")
    if next((ln for ln in lines if ln.strip()), "").startswith("%%"):
        return None, None  # the rest of a cell magic can be any language
    if any(ln.lstrip().startswith(">>>") for ln in lines):
        prompts = [re.match(r"^\s*(?:>>>|\.\.\.)(?: (.*))?$", ln) for ln in lines]
        lines = [(m.group(1) or "") if m else "" for m in prompts]
    without_magics: list[str] = []
    in_magic = False
    for line in lines:
        is_magic = line.lstrip().startswith(("!", "%")) or in_magic
        in_magic = is_magic and line.rstrip().endswith("\\")
        without_magics.append("" if is_magic else line)
    # `# your code here` as the only body of a block.
    filled: list[str] = []
    opens_block = False
    for line in without_magics:
        code = line.strip()
        if opens_block and code.startswith("#"):
            line = line[: len(line) - len(line.lstrip())] + "pass"
        if code:
            opens_block = code.endswith(":") and not code.startswith("#")
        filled.append(line)
    error: SyntaxError | None = None
    for candidate in (lines, without_magics, filled):
        try:
            return ast.parse("\n".join(candidate)), None
        except SyntaxError as exc:
            error = error or exc
        except ValueError:  # e.g. null bytes
            return None, None
    if any("..." in ln or "\u2026" in ln for ln in lines):
        return None, None
    return None, error


def _unquote(value: str) -> str:
    return _PERCENT.sub(lambda m: bytes.fromhex(m.group(0).replace("%", "")).decode("utf-8", "replace"), value)


def _link_resolves(target: str, md_dir: Path, root: Path, exists: Callable[[Path], bool]) -> bool:
    path = _unquote(re.split(r"[#?]", target, maxsplit=1)[0])
    if not path or _GITHUB_PAGE.match(path):
        return True
    if path.startswith("/"):
        # GitHub resolves these from the repo root, docs sites from the docs folder.
        rel = path.strip("/")
        docs = root / "docs"
        candidates = [root / rel, docs / rel, docs / f"{rel}.md", docs / rel / "index.md"]
    else:
        candidates = [md_dir / path]
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
            if (resolved == root or root in resolved.parents) and exists(resolved):
                return True
        except (OSError, ValueError):  # not a valid path on this system
            continue
    return False


def validate_markdown_docs(
    repo_root: Path, docs_scanned: list[str], known_paths: set[str] | None = None
) -> list[dict]:
    """Validate relative links and Python examples.

    known_paths replaces the disk check when repo_root is a partial snapshot.
    """
    root = repo_root.resolve()
    errors: list[dict] = []

    def exists(path: Path) -> bool:
        if known_paths is None:
            return path.exists()
        return path.relative_to(root).as_posix() in known_paths

    def add(kind: str, rel: str, line: int, target: str, message: str) -> None:
        errors.append({"kind": kind, "location": rel, "line": line, "target": target, "message": message})

    is_site = any(exists(root / name) for name in _SITE_CONFIGS)
    for rel in docs_scanned:
        md_path = (root / rel).resolve()
        if root not in md_path.parents or not md_path.is_file():
            continue
        try:
            text = md_path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            continue

        prose, fences = split_markdown(text)
        for number, line in prose:
            for match in _LINK.finditer(strip_code_spans(line)):
                target = match.group(1).strip("<>").strip()
                if not target or _NOT_A_FILE.search(target):
                    continue
                # A site may generate this page, and only the site's own build can tell.
                is_page = re.search(r"\.(?!html?$)\w+$", re.split(r"[#?]", target, maxsplit=1)[0]) is None
                if is_site and is_page and "/" in rel:
                    continue
                if not _link_resolves(target, md_path.parent, root, exists):
                    add("broken_link", rel, number, target, f"Broken relative link `{target}` in {rel}:{number}.")

        for fence in fences:
            if not fence.closed:
                number = fence.start - 1
                add("unclosed_fence", rel, number, fence.first_line, f"Unclosed fenced code block starting at {rel}:{number}.")
            elif fence.lang in PYTHON_LANGS and not is_history(rel):
                _, error = parse_python_fence(fence)
                if error is not None:
                    number = fence.start + (error.lineno or 1) - 1
                    add("invalid_python_fence", rel, number, fence.first_line, f"Invalid Python syntax in {rel}:{number}: {error.msg}.")
    return errors


def doc_error_key(error: dict) -> tuple[str, str, str]:
    """Identify an error without its line number, so edits above it don't make it look new."""
    return (error.get("kind", ""), error.get("location", ""), error.get("target", ""))
