#!/usr/bin/env python3
"""Deterministic Python, JS/TS (package.json) & Markdown documentation drift scanner.

Stdlib-only, zero network calls, strictly bounded to --repo.
Extracts:
  - Public __all__ exports, function signatures, and package names from Python AST
  - CLI --flags and subcommands from argparse, click, and typer AST
  - Optional package.json exports and bin entries (--lang auto/js)
  - Documented symbol references, --flags, subcommands, and Python calls in Markdown
  - Optional comparison with a git ref (--since <ref>), by scanning a temporary copy of it
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from markdown_docs import (  # noqa: E402
    PYTHON_LANGS,
    code_spans,
    is_history,
    parse_python_fence,
    split_markdown,
    strip_code_spans,
)

EXCLUDED_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    "build",
    "dist",
    "tests",
    "test",
    "fixtures",
    ".eggs",
}

TEST_DIRS = {"tests", "test"}
# In a repo that has a package, code in these places supports development.
HELPER_DIRS = {"scripts", "tools", "examples", "example", "benchmarks", "benchmark", "docs", "doc", "docs_src", "samples", "ci"}
HELPER_FILES = {"setup.py", "noxfile.py", "tasks.py", "conftest.py", "fabfile.py"}
# Other doc formats: names found there count as documented, but nothing else is checked.
LOOSE_DOC_SUFFIXES = {".rst", ".mdx", ".adoc"}

COMMON_NON_APP_FLAGS = {
    "--help",
    "--version",
    "--verbose",
    "--quiet",
    "--upgrade",
    "--editable",
    "--dev",
    "--no-cache-dir",
    "--save-dev",
    "--global",
    "--format",
}

RULE_META = {
    "missing_from_docs": ("DDG-001", "error"),
    "stale_in_docs": ("DDG-002", "error"),
    "cli_flag_missing": ("DDG-003", "error"),
    "cli_flag_stale": ("DDG-004", "warning"),
    "cli_subcommand_missing": ("DDG-005", "error"),
    "cli_subcommand_stale": ("DDG-006", "warning"),
    "kwarg_drift": ("DDG-007", "error"),
}

IGNORE_PATTERN = re.compile(r"<!--\s*docs-drift-ignore:\s*([^>]+?)\s*-->")
# Group 1 is the optional "no-" in the common `--[no-]color` notation.
FLAG_PATTERN = re.compile(r"(?<![A-Za-z0-9_-])--(\[no-\])?([A-Za-z][\w-]*)")
IMPORT_REF_PATTERN = re.compile(
    r"\bfrom[ \t]+([A-Za-z_][\w.]*)[ \t]+import[ \t]+(?:\(([^)]*)\)|([^\n`#(]+))"
)
SHELL_LANGS = {"", "bash", "sh", "shell", "console", "zsh", "powershell", "pwsh"}
COMMAND_PREFIXES = {"$", "sudo", "uv", "run", "uvx", "npx", "pipx", "poetry", "python", "python3", "py", "-m"}
# Flags on these command lines belong to the other tool, not to the scanned project.
FOREIGN_TOOLS = {
    "apt", "apt-get", "black", "brew", "bun", "cargo", "cmake", "conda", "coverage", "curl", "deno", "docker", "eslint",
    "gh", "git", "go", "helm", "kubectl", "make", "mypy", "node", "nox", "npm", "npx", "pip", "pip3", "pipx", "pnpm",
    "poetry", "pre-commit", "pytest", "ruff", "ssh", "systemctl", "terraform", "tox", "tsc", "uv", "uvicorn", "uvx",
    "vite", "wget", "yarn",
}
# API reference directives from mkdocstrings and Sphinx, with the symbol or module they render.
AUTODOC_PATTERN = re.compile(r"^\s*(?::::|\.\.\s+(?:py:)?auto\w+::|`{3,}\{auto\w+\})\s+([A-Za-z_][\w.]*)", re.M)
# Directives that render a command's whole --help output.
CLI_AUTODOC_PATTERN = re.compile(
    r"^\s*(?::::\s+mkdocs-(?:click|typer)|(?:\.\.\s+|`{3,}\{)(?:"
    r"(?:program|command)-output\b[^\n]*\s(?:--help|-h)\b|(?:click|typer|argparse|autoprogram|sphinx_argparse_cli)(?:::|\})))",
    re.M,
)
# `config.json` names a file, not the attribute `json` of a module called config.
FILE_EXTENSIONS = {
    "bat", "cfg", "cmd", "com", "conf", "css", "csv", "db", "dev", "env", "exe", "gif", "html", "ini", "io", "ipynb",
    "jpg", "js", "json", "jsx", "lock", "log", "md", "mjs", "org", "pdf", "png", "ps1", "py", "pyi", "rst", "sh", "sql",
    "svg", "toml", "ts", "tsx", "txt", "xml", "yaml", "yml", "zip",
}


@dataclass
class RepoConfig:
    src_dir: str | None = None
    docs_dir: str | None = None
    exclude: list[str] = field(default_factory=list)
    ignore: set[str] = field(default_factory=set)
    lang: str = "auto"


@dataclass
class CodeInventory:
    packages: set[str] = field(default_factory=set)
    cli_progs: set[str] = field(default_factory=set)
    exports: dict[str, str] = field(default_factory=dict)  # symbol -> rel_path
    all_public_defs: set[str] = field(default_factory=set)
    cli_flags: dict[str, str] = field(default_factory=dict)  # --flag -> rel_path
    cli_subcommands: dict[str, str] = field(default_factory=dict)  # cmd -> rel_path
    symbol_meta: dict[str, dict] = field(default_factory=dict)
    flag_meta: dict[str, dict] = field(default_factory=dict)
    subcommand_meta: dict[str, dict] = field(default_factory=dict)
    func_params: dict[str, dict] = field(default_factory=dict)
    ambiguous_funcs: set[str] = field(default_factory=set)
    export_lines: dict[str, int] = field(default_factory=dict)
    flag_aliases: dict[str, set[str]] = field(default_factory=dict)  # --flag -> its other spellings
    optional_flags: set[str] = field(default_factory=set)  # valid, but fine to leave undocumented
    module_vars: set[str] = field(default_factory=set)
    dynamic_packages: set[str] = field(default_factory=set)  # names can't be listed statically
    star_imports: list[tuple[str, str]] = field(default_factory=list)
    standalone_commands: dict[str, tuple[str, str, int, str]] = field(default_factory=dict)
    added_commands: set[str] = field(default_factory=set)
    js_packages: set[str] = field(default_factory=set)
    js_specifiers: dict[str, str] = field(default_factory=dict)  # subpath -> import specifier
    unscanned: list[str] = field(default_factory=list)
    optional_subcommands: set[str] = field(default_factory=set)
    knows_progs: bool = False  # the project declares its command names
    internal_exports: dict[str, list[tuple[str, int]]] = field(default_factory=dict)  # file -> its `__all__`
    reexports: dict[str, set[str]] = field(default_factory=dict)  # __init__ file -> modules whose `__all__` it adds
    star_reexports: dict[str, set[str]] = field(default_factory=dict)  # __init__ file -> star-imported modules
    has_dunder_all: set[str] = field(default_factory=set)


@dataclass
class DocInventory:
    files: list[str] = field(default_factory=list)
    mentioned_symbols: set[str] = field(default_factory=set)
    # The dicts below map a name to the (file, line) where it first appears.
    explicit_pkg_refs: dict[str, tuple[str, int]] = field(default_factory=dict)
    documented_flags: set[str] = field(default_factory=set)
    flag_refs: dict[str, tuple[str, int]] = field(default_factory=dict)  # without other tools' flags
    documented_subcommands: dict[str, tuple[str, int]] = field(default_factory=dict)
    nested_words: set[str] = field(default_factory=set)  # documented, but not checked for being stale
    python_calls: list[dict] = field(default_factory=list)
    ignored_tokens: set[str] = field(default_factory=set)
    unscanned: list[str] = field(default_factory=list)
    text: str = ""
    loose_files: list[str] = field(default_factory=list)
    loose_words: set[str] = field(default_factory=set)
    autodoc_modules: set[str] = field(default_factory=set)
    cli_autodoc: bool = False


@dataclass
class DriftItem:
    kind: str
    token: str
    location: str
    message: str
    rule_id: str = ""
    severity: str = "error"
    line: int | None = None
    hint: str = ""
    introduced: str | None = None


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _is_excluded(rel_path: str, exclude_globs: list[str]) -> bool:
    return any(fnmatch.fnmatch(rel_path, pat) for pat in exclude_globs)


def _is_skipped_dir(name: str, include_tests: bool = False) -> bool:
    if include_tests and name in TEST_DIRS:
        return False
    # Dot-folders hold tooling, including installed copies of this skill.
    return name in EXCLUDED_DIRS or name.startswith(".") or name.endswith(".egg-info")


def _is_this_skill(path: Path) -> bool:
    return (path / "SKILL.md").is_file() and (path / "scripts" / "collect_drift.py").is_file()


def _iter_files(
    root: Path,
    base: Path,
    suffixes: str | tuple[str, ...],
    exclude_globs: list[str] | None = None,
    include_tests: bool = False,
) -> Iterable[Path]:
    globs = exclude_globs or []
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = [
            d for d in sorted(dirnames)
            if not _is_skipped_dir(d, include_tests) and not _is_this_skill(Path(dirpath) / d)
        ]
        for fname in sorted(filenames):
            if not fname.endswith(suffixes):
                continue
            fpath = Path(dirpath) / fname
            if fpath.is_symlink() or not _is_within(fpath, root):
                continue
            rel = fpath.relative_to(root).as_posix()
            if globs and _is_excluded(rel, globs):
                continue
            yield fpath


def load_repo_config(repo_root: Path) -> RepoConfig:
    """Load optional .docs-drift.json from repo_root with boundary checks."""
    cfg_path = repo_root / ".docs-drift.json"
    if not cfg_path.exists():
        return RepoConfig()
    if cfg_path.is_symlink() or not _is_within(cfg_path, repo_root):
        raise ValueError(".docs-drift.json must be a regular file inside --repo")
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid .docs-drift.json: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(".docs-drift.json must be a JSON object")

    lang = raw.get("lang", "auto")
    if lang not in {"auto", "python", "js"}:
        raise ValueError(".docs-drift.json 'lang' must be 'auto', 'python', or 'js'")

    exclude = raw.get("exclude", [])
    if not isinstance(exclude, list) or not all(isinstance(x, str) for x in exclude):
        raise ValueError(".docs-drift.json 'exclude' must be a list of strings")

    ignore = raw.get("ignore", [])
    if not isinstance(ignore, list) or not all(isinstance(x, str) for x in ignore):
        raise ValueError(".docs-drift.json 'ignore' must be a list of strings")

    src_dir = raw.get("src_dir")
    docs_dir = raw.get("docs_dir")
    if src_dir is not None and not isinstance(src_dir, str):
        raise ValueError(".docs-drift.json 'src_dir' must be a string")
    if docs_dir is not None and not isinstance(docs_dir, str):
        raise ValueError(".docs-drift.json 'docs_dir' must be a string")

    return RepoConfig(
        src_dir=src_dir,
        docs_dir=docs_dir,
        exclude=exclude,
        ignore=set(ignore),
        lang=lang,
    )


def _first_doc_line(doc: str | None, max_len: int = 140) -> str:
    if not doc:
        return ""
    for line in doc.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:max_len] + ("..." if len(stripped) > max_len else "")
    return ""


def _format_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    parts: list[str] = []
    args = node.args

    pos_all = list(args.posonlyargs) + list(args.args)
    num_defaults = len(args.defaults)
    first_default = len(pos_all) - num_defaults

    for idx, arg in enumerate(pos_all):
        seg = arg.arg
        if arg.annotation is not None:
            seg += f": {ast.unparse(arg.annotation)}"
        if idx >= first_default:
            default_node = args.defaults[idx - first_default]
            seg += f" = {ast.unparse(default_node)}"
        parts.append(seg)
        if args.posonlyargs and idx == len(args.posonlyargs) - 1:
            parts.append("/")

    if args.vararg is not None:
        seg = f"*{args.vararg.arg}"
        if args.vararg.annotation is not None:
            seg += f": {ast.unparse(args.vararg.annotation)}"
        parts.append(seg)
    elif args.kwonlyargs:
        parts.append("*")

    for kw_arg, kw_def in zip(args.kwonlyargs, args.kw_defaults):
        seg = kw_arg.arg
        if kw_arg.annotation is not None:
            seg += f": {ast.unparse(kw_arg.annotation)}"
        if kw_def is not None:
            seg += f" = {ast.unparse(kw_def)}"
        parts.append(seg)

    if args.kwarg is not None:
        seg = f"**{args.kwarg.arg}"
        if args.kwarg.annotation is not None:
            seg += f": {ast.unparse(args.kwarg.annotation)}"
        parts.append(seg)

    ret = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    return f"({', '.join(parts)}){ret}"


def _get_kw_str(call: ast.Call, key: str) -> str:
    for kw in call.keywords:
        if kw.arg == key and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
            return kw.value.value
    return ""


def _decorator_name(dec: ast.AST) -> tuple[str, str]:
    """Return (base_name, attr_name) for a decorator expression or call."""
    target = dec.func if isinstance(dec, ast.Call) else dec
    if isinstance(target, ast.Attribute):
        base = target.value.id if isinstance(target.value, ast.Name) else ""
        return base, target.attr
    if isinstance(target, ast.Name):
        return "", target.id
    return "", ""


def _called_name(call: ast.Call) -> str:
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return call.func.id if isinstance(call.func, ast.Name) else ""


def _is_hidden(call: ast.Call) -> bool:
    """True for options the author deliberately left out of --help."""
    for kw in call.keywords:
        if kw.arg == "hidden" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
            return True
        if kw.arg == "help" and ast.unparse(kw.value).split(".")[-1] == "SUPPRESS":
            return True
    return False


def _add_flag(
    inv: CodeInventory, names: list[str], negatives: list[str], rel: str, line: int, help_text: str, hidden: bool
) -> None:
    """Register one option. Documenting any of its spellings is enough."""
    if not names or hidden:
        inv.optional_flags.update(names + negatives)
        return
    primary, *rest = names
    inv.optional_flags.update(rest + negatives)
    inv.cli_flags.setdefault(primary, rel)
    inv.flag_aliases.setdefault(primary, set()).update(rest + negatives)
    inv.flag_meta.setdefault(primary, {"line": line, "help": help_text, "location": rel})


def _extract_flags(call: ast.Call, rel: str, inv: CodeInventory) -> None:
    names: list[str] = []
    negatives: list[str] = []
    for arg in call.args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            # Click and Typer write on/off switches as "--shout/--no-shout".
            on, _, off = arg.value.partition("/")
            names += [on.strip()] if on.strip().startswith("--") and len(on.strip()) > 2 else []
            negatives += [off.strip()] if off.strip().startswith("--") else []
    if not names and not negatives:
        return
    for kw in call.keywords:
        if kw.arg == "action" and ast.unparse(kw.value).split(".")[-1] == "BooleanOptionalAction":
            negatives += [f"--no-{name[2:]}" for name in names]
    _add_flag(inv, names, negatives, rel, call.lineno, _get_kw_str(call, "help"), _is_hidden(call))


def _typer_marker(arg: ast.arg, default: ast.expr | None) -> ast.Call | None:
    """Return the typer.Option()/Argument() call attached to a parameter, if any."""
    candidates: list[ast.AST] = [default] if default is not None else []
    if isinstance(arg.annotation, ast.Subscript) and isinstance(arg.annotation.slice, ast.Tuple):
        candidates += arg.annotation.slice.elts
    for node in candidates:
        if isinstance(node, ast.Call) and _called_name(node) in {"Option", "Argument"}:
            return node
    return None


def _extract_typer_params(func: ast.FunctionDef | ast.AsyncFunctionDef, rel: str, inv: CodeInventory) -> None:
    """Typer turns parameters with a default into --options named after the parameter."""
    positional = list(func.args.posonlyargs) + list(func.args.args)
    padding = [None] * (len(positional) - len(func.args.defaults))
    pairs = list(zip(positional, padding + list(func.args.defaults)))
    pairs += list(zip(func.args.kwonlyargs, func.args.kw_defaults))
    for arg, default in pairs:
        marker = _typer_marker(arg, default)
        if marker is None and default is None:
            continue  # a positional argument
        if marker is not None:
            explicit = any(
                isinstance(a, ast.Constant) and isinstance(a.value, str) and a.value.startswith("-") for a in marker.args
            )
            if _called_name(marker) == "Argument" or explicit:
                continue
        stem = arg.arg.replace("_", "-")
        is_bool = arg.annotation is not None and re.search(r"\bbool\b", ast.unparse(arg.annotation))
        _add_flag(
            inv,
            [f"--{stem}"],
            [f"--no-{stem}"] if is_bool else [],
            rel,
            arg.lineno,
            _get_kw_str(marker, "help") if marker else "",
            _is_hidden(marker) if marker else False,
        )


def _all_entries(node: ast.AST | None) -> list[tuple[str, int]]:
    """Names and lines from an `__all__` value, including `[...] + [...]`."""
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [(e.value, e.lineno) for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _all_entries(node.left) + _all_entries(node.right)
    return []


def _module_statements(body: list[ast.stmt]) -> Iterable[ast.stmt]:
    """Yield module-level statements, looking inside if/try/with blocks."""
    for node in body:
        yield node
        for attr in ("body", "orelse", "finalbody"):
            if isinstance(node, (ast.If, ast.Try, ast.With)):
                yield from _module_statements(getattr(node, attr, []))
        for handler in getattr(node, "handlers", []):
            yield from _module_statements(handler.body)


def _add_exports(entries: list[tuple[str, int]], rel: str, inv: CodeInventory, public: bool) -> None:
    inv.has_dunder_all.add(rel)
    if not public:
        inv.internal_exports.setdefault(rel, []).extend(entries)
        inv.all_public_defs.update(sym for sym, _ in entries)
        return
    for sym, line in entries:
        if not sym.startswith("_"):
            inv.exports.setdefault(sym, rel)
            inv.export_lines.setdefault(sym, line)
            inv.all_public_defs.add(sym)


def _parse_python_source(
    source: str, rel: str, inv: CodeInventory, pkg_name_hint: str | None = None, public: bool = True
) -> None:
    """Parse a single Python source string into CodeInventory.

    pkg_name_hint is the name users import. public says whether `__all__` here is the public API.
    """
    try:
        tree = ast.parse(source, filename=rel)
    except (SyntaxError, ValueError) as exc:
        inv.unscanned.append(f"{rel} ({getattr(exc, 'msg', None) or exc})")
        return

    path = Path(rel)
    is_init = path.name == "__init__.py"
    inv.all_public_defs.add(path.parent.name if is_init else path.stem)
    if pkg_name_hint:
        inv.packages.add(pkg_name_hint)
        if is_init:
            inv.cli_progs.add(pkg_name_hint)

    for node in _module_statements(tree.body):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == "__getattr__" and pkg_name_hint:
                inv.dynamic_packages.add(pkg_name_hint)
            if node.name.startswith("_"):
                continue
            inv.all_public_defs.add(node.name)
            sig = _format_signature(node)
            doc = _first_doc_line(ast.get_docstring(node))
            inv.symbol_meta[node.name] = {"line": node.lineno, "signature": sig, "doc": doc, "location": rel}
            if node.name in inv.func_params:
                inv.ambiguous_funcs.add(node.name)
            else:
                args = node.args
                inv.func_params[node.name] = {
                    "params": {a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]},
                    "has_var_kw": args.kwarg is not None,
                    "signature": sig,
                    "line": node.lineno,
                    "location": rel,
                }
        elif isinstance(node, ast.ClassDef):
            if not node.name.startswith("_"):
                inv.all_public_defs.add(node.name)
                inv.symbol_meta.setdefault(
                    node.name,
                    {"line": node.lineno, "signature": "", "doc": _first_doc_line(ast.get_docstring(node)), "location": rel},
                )
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}
            if "__all__" in names:
                _add_exports(_all_entries(node.value), rel, inv, public)
                # `__all__ += core.__all__` makes core's names public too.
                for ref in ast.walk(node.value) if is_init and node.value else []:
                    if isinstance(ref, ast.Attribute) and ref.attr == "__all__":
                        module = ast.unparse(ref.value).replace(".", "/")
                        inv.reexports.setdefault(rel, set()).add(module)
            inv.module_vars.update(names)
            inv.all_public_defs.update(n for n in names if not n.startswith("_"))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if is_init and isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
                inv.star_reexports.setdefault(rel, set()).add((node.module or "").replace(".", "/"))
            for alias in node.names:
                if alias.name != "*":
                    inv.all_public_defs.add((alias.asname or alias.name).split(".")[0])
                elif pkg_name_hint and isinstance(node, ast.ImportFrom) and not node.level:
                    inv.star_imports.append((pkg_name_hint, (node.module or "").split(".")[0]))
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            call = node.value
            if call.args and ast.unparse(call.func) in {"__all__.append", "__all__.extend"}:
                arg = call.args[0]
                single = isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                _add_exports([(arg.value, arg.lineno)] if single else _all_entries(arg), rel, inv, public)

    uses_typer = re.search(r"^\s*(?:import|from)\s+typer\b", source, re.M) is not None
    for subnode in ast.walk(tree):
        if isinstance(subnode, ast.Call):
            func_name = _called_name(subnode)
            if func_name in {"ArgumentParser", "Typer"}:
                prog = _get_kw_str(subnode, "prog") or _get_kw_str(subnode, "name")
                if prog:
                    inv.cli_progs.add(prog)
                    inv.knows_progs = True
            elif func_name in {"add_argument", "add_option", "addoption", "option", "Option"}:
                _extract_flags(subnode, rel, inv)
            elif func_name == "add_parser":
                first = subnode.args[0] if subnode.args else None
                literal = isinstance(first, ast.Constant) and isinstance(first.value, str)
                _add_subcommand(inv, first.value if literal else _get_kw_str(subnode, "name"), rel, subnode.lineno, _get_kw_str(subnode, "help"))
            elif func_name == "add_command" and subnode.args and isinstance(subnode.args[0], (ast.Name, ast.Attribute)):
                inv.added_commands.add(ast.unparse(subnode.args[0]).split(".")[-1])
        elif isinstance(subnode, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in subnode.decorator_list:
                base, attr = _decorator_name(dec)
                if uses_typer and attr in {"command", "callback"} and base != "click":
                    _extract_typer_params(subnode, rel, inv)
                if attr == "command":
                    cmd_name = ""
                    if isinstance(dec, ast.Call):
                        first = dec.args[0] if dec.args else None
                        if isinstance(first, ast.Constant) and isinstance(first.value, str):
                            cmd_name = first.value
                        cmd_name = cmd_name or _get_kw_str(dec, "name")
                    cmd_name = cmd_name or subnode.name.replace("_", "-")
                    entry = (cmd_name, rel, subnode.lineno, _first_doc_line(ast.get_docstring(subnode)))
                    if base in {"", "click"}:
                        # A bare @click.command() is the whole program unless a group adds it.
                        inv.standalone_commands[subnode.name] = entry
                    else:
                        _add_subcommand(inv, *entry)
                elif attr == "group":
                    inv.cli_progs.add(subnode.name.replace("_", "-"))


def _add_subcommand(inv: CodeInventory, cmd: str, rel: str, line: int, help_text: str) -> None:
    if cmd:
        inv.cli_subcommands.setdefault(cmd, rel)
        inv.subcommand_meta.setdefault(cmd, {"line": line, "help": help_text, "location": rel})


def _parse_package_json_data(raw: dict, rel: str, inv: CodeInventory) -> None:
    """Extract package.json exports and bin entries into CodeInventory."""
    name = raw.get("name") if isinstance(raw.get("name"), str) else ""
    short = name.split("/")[-1]
    if short:
        inv.js_packages.add(short)
        inv.cli_progs.add(short)

    def add(sym: str, doc: str) -> None:
        inv.exports.setdefault(sym, rel)
        inv.export_lines.setdefault(sym, 1)
        inv.all_public_defs.add(sym)
        inv.symbol_meta.setdefault(sym, {"line": 1, "signature": "", "doc": doc, "location": rel})

    bin_field = raw.get("bin")
    commands = [short] if isinstance(bin_field, str) and short else list(bin_field) if isinstance(bin_field, dict) else []
    for cmd in commands:
        if not cmd.startswith("_"):
            inv.cli_progs.add(cmd)
            inv.knows_progs = True
            add(cmd, "package.json bin")

    exports_field = raw.get("exports")
    for key in exports_field if isinstance(exports_field, dict) else []:
        # Conditions ("import"), patterns and the manifest itself are not documented entry points.
        if not key.startswith("./") or "*" in key or key == "./package.json":
            continue
        clean = key[2:]
        if clean and not clean.startswith("_"):
            add(clean, f"package.json export '{key}'")
            inv.js_specifiers[clean] = f"{name}/{clean}"


def _publish_reexports(inv: CodeInventory) -> None:
    """Make an internal module's `__all__` public when its package's __init__ re-exports it."""
    for init in inv.reexports.keys() | inv.star_reexports.keys():
        modules = set(inv.reexports.get(init, ()))
        if init not in inv.has_dunder_all:
            modules |= inv.star_reexports.get(init, set())
        folder = Path(init).parent.as_posix()
        for module in filter(None, modules):
            for rel in list(inv.internal_exports):
                stem = rel.removesuffix(".py").removesuffix("/__init__")
                if stem == f"{folder}/{module}" or f"/{stem}".endswith(f"/{module}") and "/" in module:
                    _add_exports(inv.internal_exports.pop(rel), rel, inv, public=True)


def _read_script_names(folder: Path) -> set[str]:
    """Command names declared in pyproject.toml, setup.cfg or setup.py."""
    names: set[str] = set()
    for file_name in ("pyproject.toml", "setup.cfg", "setup.py"):
        path = folder / file_name
        try:
            text = path.read_text(encoding="utf-8-sig") if path.is_file() and not path.is_symlink() else ""
        except (OSError, UnicodeDecodeError):
            continue
        if file_name == "pyproject.toml":
            # tomllib needs Python 3.11, and only the keys of two simple tables matter here.
            for table in re.findall(r"^\[(?:project|tool\.poetry)\.scripts\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S):
                names.update(re.findall(r"^\s*[\"']?([\w.-]+)[\"']?\s*=", table, re.M))
        elif "console_scripts" in text:
            names.update(re.findall(r"([\w.-]+)\s*=\s*[\w.]+:[\w.]+", text))
    return names


def _is_helper(rel: Path) -> bool:
    return rel.name in HELPER_FILES if len(rel.parts) == 1 else rel.parts[0] in HELPER_DIRS


def scan_python_code(
    repo_root: Path,
    src_dir: Path,
    exclude_globs: list[str] | None = None,
    lang: str = "auto",
) -> CodeInventory:
    inv = CodeInventory()

    def is_package(folder: Path) -> bool:
        return folder != repo_root and (folder / "__init__.py").is_file()

    if lang in {"auto", "python"}:
        names = _read_script_names(repo_root) | _read_script_names(src_dir)
        inv.cli_progs |= names
        inv.knows_progs = bool(names)
        has_package = any(
            is_package(folder) and folder.name not in HELPER_DIRS and not _is_skipped_dir(folder.name)
            for parent in (repo_root, repo_root / "src") if parent.is_dir()
            for folder in parent.iterdir()
        )
        product = [
            p for p in _iter_files(repo_root, src_dir, ".py", exclude_globs)
            if not (src_dir == repo_root and has_package and _is_helper(p.relative_to(repo_root)))
        ]
        for py_file in product:
            rel_path = py_file.relative_to(repo_root)
            rel = rel_path.as_posix()
            try:
                source = py_file.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as exc:
                inv.unscanned.append(f"{rel} ({type(exc).__name__})")
                continue

            folder = py_file.parent
            is_init = py_file.name == "__init__.py"
            pkg_hint = None
            if is_init and is_package(folder) and not is_package(folder.parent):
                pkg_hint = folder.name  # a subpackage can't be imported by its own name
            elif folder == src_dir and not is_init and py_file.name not in HELPER_FILES:
                pkg_hint = py_file.stem
            is_private = any(p.startswith("_") for p in rel_path.parts[:-1]) or (rel_path.name[0] == "_" and not is_init)
            public = not is_private and (is_init or not is_package(folder))
            _parse_python_source(source, rel, inv, pkg_name_hint=pkg_hint, public=public)
            if is_init and re.search(r"^def __getattr__\b", source, re.M):
                top = folder
                while is_package(top.parent):
                    top = top.parent
                inv.dynamic_packages.add(top.name)

        # Contributor docs may mention flags of helper scripts, so know them without requiring docs.
        seen = set(product)
        helpers = CodeInventory()
        for py_file in _iter_files(repo_root, repo_root, ".py", exclude_globs, include_tests=True):
            rel_path = py_file.relative_to(repo_root)
            if py_file in seen or not (_is_helper(rel_path) or TEST_DIRS & set(rel_path.parts[:-1])):
                continue
            try:
                _parse_python_source(py_file.read_text(encoding="utf-8-sig"), rel_path.as_posix(), helpers)
            except (OSError, UnicodeDecodeError):
                continue
        inv.optional_flags |= helpers.optional_flags | helpers.cli_flags.keys()
        inv.optional_subcommands |= helpers.cli_subcommands.keys()
        _publish_reexports(inv)

    if lang in {"auto", "js"}:
        for base in dict.fromkeys([repo_root, src_dir]):
            pkg_json = base / "package.json"
            if pkg_json.is_file() and not pkg_json.is_symlink() and _is_within(pkg_json, repo_root):
                rel = pkg_json.relative_to(repo_root).as_posix()
                if exclude_globs and _is_excluded(rel, exclude_globs):
                    continue
                try:
                    raw = json.loads(pkg_json.read_text(encoding="utf-8-sig"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                    inv.unscanned.append(f"{rel} ({type(exc).__name__})")
                    continue
                if isinstance(raw, dict):
                    _parse_package_json_data(raw, rel, inv)

    for func_name in inv.added_commands & inv.standalone_commands.keys():
        _add_subcommand(inv, *inv.standalone_commands[func_name])
    # `from third_party import *` adds names that can't be seen here.
    inv.dynamic_packages.update(pkg for pkg, source_root in inv.star_imports if source_root not in inv.packages)
    return inv


def _names_in_code(code: str) -> set[str]:
    """Names that a short piece of inline code documents."""
    names = {m.group(1) for m in re.finditer(r"([A-Za-z_]\w*)\s*\(", code)}
    names.update(m.group(1) for m in re.finditer(r"\b(?:class|def|function)\s+([A-Za-z_]\w*)", code))
    if re.fullmatch(r"[@\w./-]+", code):
        names.update({code, code.removeprefix("./")})
        parts = code.split(".")
        if all(re.fullmatch(r"[A-Za-z_][\w-]*", p) for p in parts) and parts[-1].lower() not in FILE_EXTENSIONS:
            names.update(parts)
            names.update(p.replace("-", "_") for p in parts)
    return names


_PROMPT = re.compile(r"^\s*(?:\([^)]*\)\s*)?[$>%]\s+")  # `$ `, `> ` or `(.venv)$ `


def _command_words(segment: str, progs: set[str]) -> tuple[list[str], list[str]]:
    """Split a command line into leading wrappers (`uvx`, `python -m`) and the command itself."""
    words = _PROMPT.sub("", segment).split()
    wrappers: list[str] = []
    while words and words[0] not in progs and (words[0] in COMMAND_PREFIXES or re.match(r"[A-Z_]+=", words[0])):
        wrappers.append(words.pop(0))
    return wrappers, words


def _is_foreign_command(segment: str, progs: set[str], knows_progs: bool) -> bool:
    """True when a command line runs some other tool, such as `pytest --cov`."""
    wrappers, words = _command_words(segment, progs)
    if not words or words[0].startswith("-"):
        return any(w in FOREIGN_TOOLS for w in wrappers)
    command = words[0].split("/")[-1]
    if command in progs or command.endswith(".py"):
        return False
    if command in FOREIGN_TOOLS or any(w in FOREIGN_TOOLS for w in wrappers):
        return True
    # Once the project's own command names are known, any other name is another tool.
    return knows_progs and re.fullmatch(r"[A-Za-z][\w.-]*", command) is not None


def _mentions_foreign_tool(segment: str, progs: set[str]) -> bool:
    """Looser check for config examples, such as `run: pytest --cov` in YAML."""
    words = {w.split("/")[-1] for w in re.findall(r"[\w@./-]+", segment)}
    return not words & progs and bool(words & FOREIGN_TOOLS)


def _is_distinctive(word: str) -> bool:
    """CamelCase and snake_case words are code names even without backticks."""
    return "_" in word.strip("_") or re.search(r"[a-z][A-Z]|[A-Z]{2}[a-z]", word) is not None


def scan_markdown_docs(
    repo_root: Path,
    docs_dir: Path | None,
    code_inv: CodeInventory,
    exclude_globs: list[str] | None = None,
    extra_ignores: set[str] | None = None,
) -> DocInventory:
    inv = DocInventory()
    inv.ignored_tokens.update(extra_ignores or ())

    doc_paths: list[Path] = []
    for readme in sorted(repo_root.iterdir()):
        if readme.name.lower() == "readme.md" and readme.is_file() and not readme.is_symlink():
            if not (exclude_globs and _is_excluded(readme.name, exclude_globs)):
                doc_paths.append(readme)

    target_docs = docs_dir if docs_dir is not None else (repo_root / "docs")
    if target_docs.is_dir() and _is_within(target_docs, repo_root):
        doc_paths += [p for p in _iter_files(repo_root, target_docs, ".md", exclude_globs) if p not in doc_paths]

    for md_path in doc_paths:
        rel = md_path.relative_to(repo_root).as_posix()
        try:
            text = md_path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            inv.unscanned.append(f"{rel} ({type(exc).__name__})")
            continue
        inv.files.append(rel)
        _scan_document(text, rel, code_inv, inv)

    suffixes = tuple(LOOSE_DOC_SUFFIXES)
    loose = [p for p in sorted(repo_root.iterdir()) if p.is_file() and not p.is_symlink() and p.suffix in LOOSE_DOC_SUFFIXES and p.stem.lower() == "readme"]
    if target_docs.is_dir() and _is_within(target_docs, repo_root):
        loose += _iter_files(repo_root, target_docs, suffixes, exclude_globs)
    for path in loose:
        rel = path.relative_to(repo_root).as_posix()
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            inv.unscanned.append(f"{rel} ({type(exc).__name__})")
            continue
        inv.loose_files.append(rel)
        inv.text += text + "\n"
        inv.loose_words.update(re.findall(r"[A-Za-z_][\w-]*", text))
        inv.documented_flags.update(f"--{m.group(2).rstrip('-')}" for m in FLAG_PATTERN.finditer(text))

    for match in AUTODOC_PATTERN.finditer(inv.text):
        inv.autodoc_modules.add(match.group(1))
        inv.mentioned_symbols.add(match.group(1).split(".")[-1])
    inv.cli_autodoc = CLI_AUTODOC_PATTERN.search(inv.text) is not None
    return inv


def _scan_document(text: str, rel: str, code_inv: CodeInventory, inv: DocInventory) -> None:
    progs = code_inv.cli_progs | code_inv.packages
    history = is_history(rel)
    inv.text += text + "\n"
    inv.mentioned_symbols.update(w for w in re.findall(r"[A-Za-z_]\w*", text) if _is_distinctive(w))

    for match in IGNORE_PATTERN.finditer(text):
        inv.ignored_tokens.update(tok for tok in re.split(r"[\s,]+", match.group(1).strip()) if tok)

    # Same length as the original, so offsets still map to line numbers.
    joined = text.replace("\\\n", "  ")
    for match in IMPORT_REF_PATTERN.finditer(joined):
        package = match.group(1).split(".")[0]
        if package not in code_inv.packages:
            continue
        names = re.sub(r"#[^\n]*", "", match.group(2) if match.group(2) is not None else match.group(3))
        for index, part in enumerate(names.split(",")):
            found = re.match(r"\s*([A-Za-z_]\w*)\s*(as\s+\w+)?\s*[.;]?\s*$", part)
            if not found and index == 0:
                found = re.match(r"\s*([A-Za-z_]\w*)", part)
            if not found:
                if part.strip():
                    break  # prose after the import, not another name
                continue
            sym = found.group(1)
            inv.mentioned_symbols.add(sym)
            if not history and not sym.startswith("_") and package not in code_inv.dynamic_packages:
                inv.explicit_pkg_refs.setdefault(sym, (rel, text.count("\n", 0, match.start()) + 1))

    def add_flags(segment: str, number: int, foreign: bool = False) -> None:
        for match in FLAG_PATTERN.finditer(segment):
            name = match.group(2).rstrip("-")
            for flag in ([f"--{name}", f"--no-{name}"] if match.group(1) else [f"--{name}"]):
                if flag in COMMON_NON_APP_FLAGS:
                    continue
                inv.documented_flags.add(flag)
                if not foreign and not history:
                    inv.flag_refs.setdefault(flag, (rel, number))

    def add_command(segment: str, number: int) -> None:
        _, words = _command_words(segment, progs)
        if words and words[0] in progs:
            inv.mentioned_symbols.add(words[0])
            if len(words) > 1 and re.fullmatch(r"[a-z][a-z0-9_-]*", words[1]):
                if history:
                    inv.nested_words.add(words[1])
                else:
                    inv.documented_subcommands.setdefault(words[1], (rel, number))
                # `acme remote add` also documents the nested command `add`.
                if len(words) > 2:
                    inv.nested_words.add(words[2])

    prose, fences = split_markdown(text)
    for number, line in prose:
        add_flags(strip_code_spans(line), number)
        heading = re.match(r"^\s*#{1,6}\s+(.*?)\s*#*\s*$", line)
        if heading and re.fullmatch(r"(?:(?:class|def|function)\s+)?[\w.]+(?:\(.*\).*)?", heading.group(1)):
            inv.mentioned_symbols |= _names_in_code(heading.group(1))
        for span in code_spans(line):
            inv.mentioned_symbols |= _names_in_code(span)
            add_flags(span, number, _is_foreign_command(span, progs, code_inv.knows_progs))
            add_command(span, number)
            ref = re.match(r"([A-Za-z_]\w*)\.([A-Za-z_]\w*)(\(|$)", span)
            if not ref or ref.group(2).startswith("_"):
                continue
            package, sym, call = ref.groups()
            is_file_name = not call and sym.lower() in FILE_EXTENSIONS
            # `app.run` usually means the object named `app`, not the module app.py.
            is_object = package in code_inv.module_vars or package in code_inv.dynamic_packages
            if package in code_inv.packages and not is_file_name and not is_object and not history:
                inv.explicit_pkg_refs.setdefault(sym, (rel, number))

    for fence in fences:
        if fence.lang in PYTHON_LANGS:
            tree, _ = parse_python_fence(fence)
            if tree is not None and not history:
                _extract_python_calls(tree, rel, fence.start, code_inv.packages, inv)
        foreign = False
        # In a terminal session with `$` prompts, the lines without one are output.
        has_prompts = any(_PROMPT.match(line) for line in fence.lines)
        for number, line in enumerate(fence.lines, start=fence.start):
            for segment in re.split(r"&&|\|\||[;|]", line):
                # A trailing backslash carries the command over to the next line.
                if fence.lang in SHELL_LANGS:
                    runs_other_tool = _is_foreign_command(segment, progs, code_inv.knows_progs)
                else:
                    runs_other_tool = _mentions_foreign_tool(segment, progs)
                foreign = runs_other_tool or (foreign and segment.lstrip().startswith("-"))
                add_flags(segment, number, foreign)
                if fence.lang in SHELL_LANGS:
                    if not has_prompts or _PROMPT.match(line):
                        add_command(segment, number)
                    foreign = foreign and line.rstrip().endswith(("\\", "`"))


def _extract_python_calls(tree: ast.Module, rel: str, start_line: int, packages: set[str], inv: DocInventory) -> None:
    # Names the example defines itself or imports from elsewhere are not this repo's functions.
    local: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            local.add(node.name)
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] not in packages:
            local.update(a.asname or a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            local.update(a.asname for a in node.names if a.asname)

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in packages:
            inv.mentioned_symbols.add(node.attr)
        if not isinstance(node, ast.Call):
            continue
        func_name = ""
        if isinstance(node.func, ast.Name) and node.func.id not in local:
            func_name = node.func.id
        elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            if node.func.value.id in packages:
                func_name = node.func.attr
        if not func_name:
            continue
        inv.mentioned_symbols.add(func_name)
        kwargs = [kw.arg for kw in node.keywords if kw.arg is not None]
        if kwargs:
            inv.python_calls.append(
                {"func": func_name, "kwargs": kwargs, "location": rel, "line": start_line + node.lineno - 1}
            )


def run_git(repo_root: Path, *args: str, stdin: bytes | None = None) -> bytes | None:
    """Run git and return stdout, or None when git is missing or the command fails."""
    try:
        proc = subprocess.run(["git", "-C", str(repo_root), *args], input=stdin, capture_output=True, check=False)
    except OSError:
        return None
    return proc.stdout if proc.returncode == 0 else None


def materialize_ref(repo_root: Path, git_ref: str, dest: Path) -> set[str]:
    """Write the scannable files of git_ref into dest and return every path that existed there."""
    if git_ref.startswith("-") or run_git(repo_root, "rev-parse", "--verify", "--quiet", f"{git_ref}^{{commit}}") is None:
        raise ValueError(f"Invalid git ref: {git_ref}")
    listing = run_git(repo_root, "ls-tree", "-r", "-z", git_ref)
    if listing is None:
        raise ValueError(f"Failed to list files at git ref: {git_ref}")

    known = {"."}
    wanted: list[tuple[str, str]] = []
    for entry in listing.decode("utf-8", errors="replace").split("\0"):
        meta, _, rel = entry.partition("\t")
        if not rel:
            continue
        path = Path(rel)
        known.add(rel)
        known.update(p.as_posix() for p in path.parents)
        mode, _, sha = meta.split()
        scannable = path.suffix in {".py", ".md", *LOOSE_DOC_SUFFIXES} or path.name.lower() in {
            "package.json", "readme.md", "pyproject.toml", "setup.cfg",
        }
        if mode.startswith("100") and scannable and not any(_is_skipped_dir(p, include_tests=True) for p in path.parts[:-1]):
            wanted.append((sha, rel))

    data = run_git(repo_root, "cat-file", "--batch", stdin="".join(f"{sha}\n" for sha, _ in wanted).encode())
    if data is None:
        raise ValueError(f"Failed to read files at git ref: {git_ref}")
    offset = 0
    for _, rel in wanted:
        newline = data.index(b"\n", offset)
        header = data[offset:newline].split()
        offset = newline + 1
        if header[-1] == b"missing":
            continue
        size = int(header[-1])
        target = dest / rel
        if _is_within(target, dest):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data[offset : offset + size])
        offset += size + 1
    return known


def get_changed_files_since(repo_root: Path, git_ref: str) -> list[str]:
    out = run_git(repo_root, "diff", "--name-only", "-z", f"{git_ref}..HEAD")
    return [p for p in (out or b"").decode("utf-8", errors="replace").split("\0") if p]


def _compare(code_inv: CodeInventory, doc_inv: DocInventory) -> dict[str, list[DriftItem]]:
    """List every disagreement between the code and the docs."""
    found: dict[str, list[DriftItem]] = {kind: [] for kind in RULE_META}
    ignored = doc_inv.ignored_tokens

    def add(kind: str, token: str, location: str, message: str, line: int | None, hint: str) -> None:
        rule_id, severity = RULE_META[kind]
        found[kind].append(DriftItem(kind, token, location, message, rule_id, severity, line, hint))

    def is_autodocumented(rel: str) -> bool:
        module = rel.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
        return any(f".{module}".endswith(f".{target}") for target in doc_inv.autodoc_modules)

    def removal_hint(token: str, location: str) -> str:
        return f"Remove `{token}` from {location} or add `<!-- docs-drift-ignore: {token} -->`."

    for sym, rel in sorted(code_inv.exports.items()):
        specifier = code_inv.js_specifiers.get(sym)
        if sym in ignored or sym in doc_inv.mentioned_symbols or sym in doc_inv.loose_words:
            continue
        if (specifier and specifier in doc_inv.text) or is_autodocumented(rel):
            continue
        meta = code_inv.symbol_meta.get(sym, {})
        doc = meta.get("doc", "")
        # A re-exported symbol is defined in another file, so use the line in `__all__`.
        line = meta["line"] if meta.get("location") == rel else code_inv.export_lines.get(sym)
        add(
            "missing_from_docs", sym, rel,
            f"Exported symbol `{sym}` in {rel} is not documented in README/docs.", line,
            f"Document `{sym}{meta.get('signature', '')}`" + (f" — {doc}" if doc else ""),
        )

    for sym, (rel, line) in sorted(doc_inv.explicit_pkg_refs.items()):
        if sym not in ignored and sym not in code_inv.all_public_defs:
            add(
                "stale_in_docs", sym, rel,
                f"Documented symbol `{sym}` in {rel} does not exist in source.", line, removal_hint(sym, rel),
            )

    for flag, rel in sorted(code_inv.cli_flags.items()) if not doc_inv.cli_autodoc else []:
        spellings = {flag} | code_inv.flag_aliases.get(flag, set())
        if spellings & ignored or flag in COMMON_NON_APP_FLAGS or spellings & doc_inv.documented_flags:
            continue
        meta = code_inv.flag_meta.get(flag, {})
        help_text = meta.get("help", "")
        add(
            "cli_flag_missing", flag, rel,
            f"CLI flag `{flag}` defined in {rel} is missing from README/docs.", meta.get("line"),
            f"Document `{flag}`" + (f" ({help_text})" if help_text else ""),
        )

    if code_inv.cli_flags:
        for flag, (rel, line) in sorted(doc_inv.flag_refs.items()):
            if flag not in ignored and flag not in code_inv.cli_flags and flag not in code_inv.optional_flags:
                add(
                    "cli_flag_stale", flag, rel,
                    f"Documented CLI flag `{flag}` in {rel} is not defined in code.", line, removal_hint(flag, rel),
                )

    for cmd, rel in sorted(code_inv.cli_subcommands.items()) if not doc_inv.cli_autodoc else []:
        spellings = {cmd, cmd.replace("-", "_")}
        documented = (
            doc_inv.mentioned_symbols | doc_inv.nested_words | doc_inv.loose_words | doc_inv.documented_subcommands.keys()
        )
        if cmd in ignored or spellings & documented:
            continue
        meta = code_inv.subcommand_meta.get(cmd, {})
        help_text = meta.get("help", "")
        add(
            "cli_subcommand_missing", cmd, rel,
            f"CLI subcommand `{cmd}` defined in {rel} is missing from README/docs.", meta.get("line"),
            f"Document subcommand `{cmd}`" + (f" ({help_text})" if help_text else ""),
        )

    if code_inv.cli_subcommands:
        known = {c.replace("_", "-") for c in code_inv.cli_subcommands.keys() | code_inv.optional_subcommands}
        for cmd, (rel, line) in sorted(doc_inv.documented_subcommands.items()):
            if cmd not in ignored and cmd.replace("_", "-") not in known:
                add(
                    "cli_subcommand_stale", cmd, rel,
                    f"Documented CLI subcommand `{cmd}` in {rel} is not defined in code.", line, removal_hint(cmd, rel),
                )

    seen: set[tuple[str, str, int]] = set()
    for call in doc_inv.python_calls:
        fname = call["func"]
        fmeta = code_inv.func_params.get(fname)
        if fmeta is None or fname in code_inv.ambiguous_funcs or fmeta["has_var_kw"]:
            continue
        for kw in call["kwargs"]:
            tok = f"{fname}({kw}=...)"
            key = (tok, call["location"], call["line"])
            if kw in fmeta["params"] or tok in ignored or kw in ignored or key in seen:
                continue
            seen.add(key)
            add(
                "kwarg_drift", tok, call["location"],
                f"Documented call `{tok}` in {call['location']}:{call['line']} does not match `{fname}{fmeta['signature']}`.",
                call["line"],
                f"Update call to match `{fname}{fmeta['signature']}` in {fmeta['location']}:{fmeta['line']}.",
            )
    return found


def _identity(item: DriftItem) -> tuple[str, ...]:
    """Match a finding across two versions even if code or docs moved."""
    if item.kind == "kwarg_drift":
        return (item.kind, item.token, item.location)
    return (item.kind, item.token)


def collect_drift(
    repo_root: Path,
    src_dir: Path | None = None,
    docs_dir: Path | None = None,
    since_ref: str | None = None,
    new_only: bool = False,
    lang: str | None = None,
    base_root: Path | None = None,
) -> dict:
    """Scan repo_root. With since_ref, label each finding by whether that ref already had it.

    base_root may point at an existing materialize_ref() snapshot of since_ref.
    """
    root = repo_root.resolve()
    if not root.is_dir():
        raise ValueError(f"--repo does not exist or is not a directory: {repo_root}")

    cfg = load_repo_config(root)
    eff_src = src_dir if src_dir is not None else Path(cfg.src_dir or ".")
    eff_docs = docs_dir if docs_dir is not None else (Path(cfg.docs_dir) if cfg.docs_dir else None)
    eff_lang = lang if lang is not None else cfg.lang

    if not _is_within(root / eff_src, root) or not (root / eff_src).is_dir():
        raise ValueError("--src-dir must be an existing directory inside --repo")
    if eff_docs is not None and not _is_within(root / eff_docs, root):
        raise ValueError("--docs-dir must stay inside --repo")

    def scan(base: Path) -> tuple[CodeInventory, DocInventory]:
        code = scan_python_code(base, (base / eff_src).resolve(), cfg.exclude, eff_lang)
        docs = (base / eff_docs).resolve() if eff_docs else None
        return code, scan_markdown_docs(base, docs, code, cfg.exclude, cfg.ignore)

    code_inv, doc_inv = scan(root)
    categories = _compare(code_inv, doc_inv)
    base_docs: list[str] = []
    pre_existing = 0

    if since_ref:
        # Run the same comparison on the old version. Whatever it already reports isn't new.
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = (base_root or Path(tmp)).resolve()
            if base_root is None:
                materialize_ref(root, since_ref, snapshot)
            base_code, base_doc_inv = scan(snapshot)
        base_docs = base_doc_inv.files
        old = {_identity(i) for items in _compare(base_code, base_doc_inv).values() for i in items}
        for items in categories.values():
            for item in items:
                item.introduced = "pre_existing" if _identity(item) in old else "new_in_release"
                pre_existing += item.introduced == "pre_existing"
                # The old version had it, so this isn't some other tool's flag: it was removed or renamed.
                removed = base_code.cli_flags if item.kind == "cli_flag_stale" else base_code.cli_subcommands
                if item.kind in {"cli_flag_stale", "cli_subcommand_stale"} and item.token in removed:
                    item.severity = "error"
        if new_only:
            categories = {k: [i for i in v if i.introduced == "new_in_release"] for k, v in categories.items()}

    notes = [f"Skipped, could not be read: {entry}" for entry in code_inv.unscanned + doc_inv.unscanned]
    if doc_inv.loose_files:
        notes.append(
            f"{len(doc_inv.loose_files)} .rst/.mdx/.adoc files were only searched for names. "
            "Stale names, examples and links in them were not checked."
        )
    if doc_inv.cli_autodoc:
        notes.append("The docs generate CLI help automatically, so undocumented flags and subcommands were not reported.")
    if not doc_inv.files and not doc_inv.loose_files:
        notes.append("No README.md or docs/*.md found.")
    if not (code_inv.exports or code_inv.cli_flags or code_inv.cli_subcommands):
        notes.append("Nothing to check: no __all__ exports, package.json entry points, CLI flags or subcommands found.")

    total = sum(len(v) for v in categories.values())
    summary = {
        "exports_checked": len(code_inv.exports),
        "cli_flags_checked": len(code_inv.cli_flags),
        "cli_subcommands_checked": len(code_inv.cli_subcommands),
        **{k: len(v) for k, v in categories.items()},
        "total_drift": total,
        "status": "PASS" if total == 0 else "DRIFT_DETECTED",
    }
    result = {
        "repo": root.name,
        "packages_detected": sorted(code_inv.packages | code_inv.js_packages),
        "docs_scanned": doc_inv.files,
        "notes": notes,
        "summary": summary,
        "drift": {k: [asdict(i) for i in v] for k, v in categories.items()},
    }
    if since_ref:
        summary["new_in_release"] = sum(i.introduced == "new_in_release" for v in categories.values() for i in v)
        summary["pre_existing"] = pre_existing
        result["since_ref"] = since_ref
        result["base_docs_scanned"] = base_docs
        result["changed_files_since"] = get_changed_files_since(root, since_ref)
    return result


def format_markdown(report: dict) -> str:
    s = report["summary"]
    lines = [
        f"# Docs-Drift Report ({s['status']})",
        "",
        f"- **Exports checked:** {s['exports_checked']}",
        f"- **CLI flags checked:** {s['cli_flags_checked']}",
        f"- **CLI subcommands checked:** {s['cli_subcommands_checked']}",
        f"- **Total drift items:** {s['total_drift']}",
        "",
    ]
    lines.extend(f"> {note}" for note in report["notes"])
    if s["total_drift"] == 0:
        lines.append("No documentation drift detected.")
        return "\n".join(lines)

    lines.append("| Rule | Severity | Category | Token | Location | Detail |")
    lines.append("| :--- | :--- | :--- | :--- | :--- | :--- |")
    for items in report["drift"].values():
        for item in items:
            loc = f"{item['location']}:{item['line']}" if item.get("line") else item["location"]
            lines.append(
                f"| `{item['rule_id']}` | `{item['severity']}` | `{item['kind']}` | `{item['token']}` | `{loc}` | {item['message']} |"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfig = getattr(stream, "reconfigure", None)
        if callable(reconfig):
            reconfig(errors="replace")
    parser = argparse.ArgumentParser(description="Scan a repository for documentation drift.")
    parser.add_argument("--repo", default=".", help="Path to repository root (default: .)")
    parser.add_argument("--src-dir", default=None, help="Optional relative source subdirectory")
    parser.add_argument("--docs-dir", default=None, help="Optional relative docs subdirectory")
    parser.add_argument("--since", default=None, help="Optional git tag/ref for AST diffing")
    parser.add_argument("--new-only", action="store_true", help="With --since, report only new_in_release drift")
    parser.add_argument("--lang", choices=["auto", "python", "js"], default=None, help="Language mode")
    parser.add_argument("--format", choices=["json", "md"], default="json", help="Output format")
    parser.add_argument("--fail-on-drift", action="store_true", help="Exit 1 if any drift is found")
    args = parser.parse_args(argv)

    try:
        report = collect_drift(
            repo_root=Path(args.repo),
            src_dir=Path(args.src_dir) if args.src_dir else None,
            docs_dir=Path(args.docs_dir) if args.docs_dir else None,
            since_ref=args.since,
            new_only=args.new_only,
            lang=args.lang,
        )
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2

    if args.format == "md":
        print(format_markdown(report))
    else:
        print(json.dumps(report, indent=2))

    if args.fail_on_drift and report["summary"]["total_drift"] > 0:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
