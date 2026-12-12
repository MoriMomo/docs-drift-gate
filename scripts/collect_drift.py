#!/usr/bin/env python3
"""Deterministic Python, JS/TS (package.json) & Markdown documentation drift scanner.

Stdlib-only, zero network calls, strictly bounded to --repo.
Extracts:
  - Public __all__ exports, function signatures, and package names from Python AST
  - CLI --flags and subcommands from argparse, click, and typer AST
  - Optional package.json exports and bin entries (--lang auto/js)
  - Documented symbol references, --flags, subcommands, and Python calls in Markdown
  - Optional git-tag AST diffing (--since <ref>) via git cat-file --batch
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
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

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
FLAG_PATTERN = re.compile(r"(?<![A-Za-z0-9_])(--[a-z][a-z0-9-]{1,})")
IMPORT_REF_PATTERN = re.compile(
    r"from\s+([a-zA-Z_][a-zA-Z0-9_.]*)\s+import\s+([a-zA-Z_][a-zA-Z0-9_,\s]+)"
)
ATTR_REF_PATTERN = re.compile(r"`([a-zA-Z_][a-zA-Z0-9_]*)\.([a-zA-Z_][a-zA-Z0-9_]*)`")
BACKTICK_IDENT_PATTERN = re.compile(r"`([a-zA-Z_][a-zA-Z0-9_-]*)`")
FENCE_START_PATTERN = re.compile(r"^\s*```([a-zA-Z0-9_-]*)\s*$")
FENCE_END_PATTERN = re.compile(r"^\s*```\s*$")
SHELL_LANGS = {"", "bash", "sh", "shell", "console", "zsh", "powershell", "pwsh"}
PYTHON_LANGS = {"python", "py"}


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


@dataclass
class DocInventory:
    files: list[str] = field(default_factory=list)
    mentioned_symbols: set[str] = field(default_factory=set)
    explicit_pkg_refs: dict[str, str] = field(default_factory=dict)  # symbol -> rel_path
    documented_flags: dict[str, str] = field(default_factory=dict)  # --flag -> rel_path
    documented_subcommands: dict[str, str] = field(default_factory=dict)  # cmd -> rel_path
    python_calls: list[dict] = field(default_factory=list)
    ignored_tokens: set[str] = field(default_factory=set)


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


def _iter_files(
    root: Path,
    base: Path,
    suffix: str,
    exclude_globs: list[str] | None = None,
) -> Iterable[Path]:
    globs = exclude_globs or []
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = [
            d for d in sorted(dirnames)
            if d not in EXCLUDED_DIRS and not d.endswith(".egg-info")
        ]
        for fname in sorted(filenames):
            if not fname.endswith(suffix):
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
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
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


def _extract_string_list(node: ast.AST) -> list[str]:
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return [
            elt.value
            for elt in node.elts
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
        ]
    return []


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


def _extract_cli_from_call(call: ast.Call) -> tuple[list[tuple[str, str]], list[tuple[str, str]], str]:
    """Extract (flags_with_help, subcommands_with_help, prog_name) from an AST Call."""
    flags: list[tuple[str, str]] = []
    subcmds: list[tuple[str, str]] = []
    prog = ""

    func_name = ""
    if isinstance(call.func, ast.Attribute):
        func_name = call.func.attr
    elif isinstance(call.func, ast.Name):
        func_name = call.func.id

    help_text = _get_kw_str(call, "help")

    if func_name in {"ArgumentParser", "Typer"}:
        prog = _get_kw_str(call, "prog") or _get_kw_str(call, "name")

    if func_name in {"add_argument", "option", "Option"}:
        for arg in call.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                if arg.value.startswith("--") and len(arg.value) > 2:
                    flags.append((arg.value, help_text))
        # Typer also supports param_decls or string flags in Option("--flag")
    elif func_name == "add_parser":
        if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
            subcmds.append((call.args[0].value, help_text))
        else:
            name = _get_kw_str(call, "name")
            if name:
                subcmds.append((name, help_text))

    return flags, subcmds, prog


def _parse_python_source(
    source: str,
    rel: str,
    inv: CodeInventory,
    is_pkg_init: bool = False,
    pkg_name_hint: str | None = None,
) -> None:
    """Parse a single Python source string into CodeInventory."""
    try:
        tree = ast.parse(source, filename=rel)
    except SyntaxError:
        return

    if is_pkg_init and pkg_name_hint:
        inv.packages.add(pkg_name_hint)
        inv.cli_progs.add(pkg_name_hint)
    elif pkg_name_hint:
        inv.packages.add(pkg_name_hint)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("_"):
                inv.all_public_defs.add(node.name)
                sig = _format_signature(node)
                doc = _first_doc_line(ast.get_docstring(node))
                inv.symbol_meta[node.name] = {
                    "line": node.lineno,
                    "signature": sig,
                    "doc": doc,
                    "location": rel,
                }
                params = {
                    a.arg for a in (list(node.args.posonlyargs) + list(node.args.args) + list(node.args.kwonlyargs))
                }
                has_var_kw = node.args.kwarg is not None
                if node.name in inv.func_params:
                    inv.ambiguous_funcs.add(node.name)
                else:
                    inv.func_params[node.name] = {
                        "params": params,
                        "has_var_kw": has_var_kw,
                        "signature": sig,
                        "line": node.lineno,
                        "location": rel,
                        "doc": doc,
                    }
        elif isinstance(node, ast.ClassDef):
            if not node.name.startswith("_"):
                inv.all_public_defs.add(node.name)
                inv.symbol_meta.setdefault(
                    node.name,
                    {
                        "line": node.lineno,
                        "signature": "",
                        "doc": _first_doc_line(ast.get_docstring(node)),
                        "location": rel,
                    },
                )
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    for sym in _extract_string_list(node.value):
                        if not sym.startswith("_"):
                            inv.exports.setdefault(sym, rel)
                            inv.all_public_defs.add(sym)
                            inv.symbol_meta.setdefault(
                                sym, {"line": node.lineno, "signature": "", "doc": "", "location": rel}
                            )
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == "__all__" and node.value:
                for sym in _extract_string_list(node.value):
                    if not sym.startswith("_"):
                        inv.exports.setdefault(sym, rel)
                        inv.all_public_defs.add(sym)
                        inv.symbol_meta.setdefault(
                            sym, {"line": node.lineno, "signature": "", "doc": "", "location": rel}
                        )

    for subnode in ast.walk(tree):
        if isinstance(subnode, ast.Call):
            flags, subcmds, prog = _extract_cli_from_call(subnode)
            if prog:
                inv.cli_progs.add(prog)
            for flag, help_text in flags:
                inv.cli_flags.setdefault(flag, rel)
                inv.flag_meta.setdefault(
                    flag, {"line": subnode.lineno, "help": help_text, "location": rel}
                )
            for cmd, help_text in subcmds:
                inv.cli_subcommands.setdefault(cmd, rel)
                inv.subcommand_meta.setdefault(
                    cmd, {"line": subnode.lineno, "help": help_text, "location": rel}
                )
        elif isinstance(subnode, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in subnode.decorator_list:
                base, attr = _decorator_name(dec)
                if attr == "command":
                    cmd_name = ""
                    if isinstance(dec, ast.Call) and dec.args:
                        first = dec.args[0]
                        if isinstance(first, ast.Constant) and isinstance(first.value, str):
                            cmd_name = first.value
                    if not cmd_name and isinstance(dec, ast.Call):
                        cmd_name = _get_kw_str(dec, "name")
                    if not cmd_name:
                        cmd_name = subnode.name.replace("_", "-")
                    doc = _first_doc_line(ast.get_docstring(subnode))
                    inv.cli_subcommands.setdefault(cmd_name, rel)
                    inv.subcommand_meta.setdefault(
                        cmd_name, {"line": subnode.lineno, "help": doc, "location": rel}
                    )
                elif attr == "group":
                    inv.cli_progs.add(subnode.name.replace("_", "-"))


def _parse_package_json_data(raw: dict, rel: str, inv: CodeInventory) -> None:
    """Extract package.json exports and bin entries into CodeInventory."""
    pkg_name = raw.get("name")
    if isinstance(pkg_name, str) and pkg_name:
        short = pkg_name.split("/")[-1]
        inv.packages.add(short)
        inv.cli_progs.add(short)

    bin_field = raw.get("bin")
    if isinstance(bin_field, str) and isinstance(pkg_name, str) and pkg_name:
        cmd = pkg_name.split("/")[-1]
        inv.cli_progs.add(cmd)
        inv.exports.setdefault(cmd, rel)
        inv.all_public_defs.add(cmd)
        inv.symbol_meta.setdefault(cmd, {"line": 1, "signature": "", "doc": "package.json bin", "location": rel})
    elif isinstance(bin_field, dict):
        for cmd in bin_field:
            if isinstance(cmd, str) and not cmd.startswith("_"):
                inv.cli_progs.add(cmd)
                inv.exports.setdefault(cmd, rel)
                inv.all_public_defs.add(cmd)
                inv.symbol_meta.setdefault(cmd, {"line": 1, "signature": "", "doc": "package.json bin", "location": rel})

    exports_field = raw.get("exports")
    if isinstance(exports_field, dict):
        for exp_key in exports_field:
            if not isinstance(exp_key, str):
                continue
            if exp_key == ".":
                continue
            clean = exp_key.lstrip("./")
            if clean and not clean.startswith("_"):
                inv.exports.setdefault(clean, rel)
                inv.all_public_defs.add(clean)
                inv.symbol_meta.setdefault(
                    clean, {"line": 1, "signature": "", "doc": f"package.json export '{exp_key}'", "location": rel}
                )


def scan_python_code(
    repo_root: Path,
    src_dir: Path,
    exclude_globs: list[str] | None = None,
    lang: str = "auto",
) -> CodeInventory:
    inv = CodeInventory()
    if lang in {"auto", "python"}:
        for py_file in _iter_files(repo_root, src_dir, ".py", exclude_globs):
            rel = py_file.relative_to(repo_root).as_posix()
            try:
                source = py_file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue

            is_init = py_file.name == "__init__.py" and py_file.parent != repo_root
            pkg_hint = None
            if is_init:
                pkg_hint = py_file.parent.name
            elif py_file.parent == src_dir and py_file.stem not in {"setup", "conftest"}:
                pkg_hint = py_file.stem

            _parse_python_source(source, rel, inv, is_pkg_init=is_init, pkg_name_hint=pkg_hint)

    if lang in {"auto", "js"}:
        for base in dict.fromkeys([repo_root, src_dir]):
            pkg_json = base / "package.json"
            if pkg_json.is_file() and not pkg_json.is_symlink() and _is_within(pkg_json, repo_root):
                rel = pkg_json.relative_to(repo_root).as_posix()
                if exclude_globs and _is_excluded(rel, exclude_globs):
                    continue
                try:
                    raw = json.loads(pkg_json.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if isinstance(raw, dict):
                    _parse_package_json_data(raw, rel, inv)

    return inv


def scan_markdown_docs(
    repo_root: Path,
    docs_dir: Path | None,
    code_inv: CodeInventory,
    exclude_globs: list[str] | None = None,
    extra_ignores: set[str] | None = None,
) -> DocInventory:
    inv = DocInventory()
    if extra_ignores:
        inv.ignored_tokens.update(extra_ignores)

    doc_paths: list[Path] = []
    for candidate in ("README.md", "readme.md"):
        readme = repo_root / candidate
        if readme.is_file() and not readme.is_symlink() and _is_within(readme, repo_root):
            rel = readme.relative_to(repo_root).as_posix()
            if not (exclude_globs and _is_excluded(rel, exclude_globs)):
                doc_paths.append(readme)
            break

    target_docs = docs_dir if docs_dir is not None else (repo_root / "docs")
    if target_docs.is_dir() and _is_within(target_docs, repo_root):
        for md_file in _iter_files(repo_root, target_docs, ".md", exclude_globs):
            if md_file not in doc_paths:
                doc_paths.append(md_file)

    progs = code_inv.cli_progs | code_inv.packages

    for md_path in doc_paths:
        rel = md_path.relative_to(repo_root).as_posix()
        try:
            text = md_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        inv.files.append(rel)

        for match in IGNORE_PATTERN.finditer(text):
            for tok in re.split(r"[\s,]+", match.group(1).strip()):
                if tok:
                    inv.ignored_tokens.add(tok)

        for match in BACKTICK_IDENT_PATTERN.finditer(text):
            tok = match.group(1)
            inv.mentioned_symbols.add(tok)
            inv.mentioned_symbols.add(tok.replace("-", "_"))

        for match in IMPORT_REF_PATTERN.finditer(text):
            pkg_root = match.group(1).split(".")[0]
            if pkg_root in code_inv.packages:
                for raw_sym in match.group(2).split(","):
                    sym = raw_sym.strip().split(" as ")[0].strip()
                    if sym and sym != "*" and not sym.startswith("_"):
                        inv.mentioned_symbols.add(sym)
                        inv.explicit_pkg_refs.setdefault(sym, rel)

        for match in ATTR_REF_PATTERN.finditer(text):
            pkg_name, sym = match.group(1), match.group(2)
            if pkg_name in code_inv.packages and not sym.startswith("_"):
                inv.mentioned_symbols.add(sym)
                inv.explicit_pkg_refs.setdefault(sym, rel)

        for match in FLAG_PATTERN.finditer(text):
            flag = match.group(1)
            if flag not in COMMON_NON_APP_FLAGS:
                inv.documented_flags.setdefault(flag, rel)

        # Parse fenced code blocks for Python calls and shell CLI subcommands
        lines = text.splitlines()
        in_fence = False
        fence_lang = ""
        fence_start = 0
        fence_lines: list[str] = []

        for idx, line in enumerate(lines, start=1):
            if not in_fence:
                m_start = FENCE_START_PATTERN.match(line)
                if m_start:
                    in_fence = True
                    fence_lang = m_start.group(1).lower()
                    fence_start = idx + 1
                    fence_lines = []
                else:
                    # Also check inline backtick CLI invocations like `acme deploy`
                    for inline_m in re.finditer(r"`([a-zA-Z0-9_-]+)\s+([a-z][a-z0-9_-]*)(?:\s|`)", line):
                        prog, subcmd = inline_m.group(1), inline_m.group(2)
                        if prog in progs and not subcmd.startswith("-"):
                            inv.documented_subcommands.setdefault(subcmd, rel)
            else:
                if FENCE_END_PATTERN.match(line):
                    block = "\n".join(fence_lines)
                    if fence_lang in PYTHON_LANGS:
                        _extract_python_calls(block, rel, fence_start, code_inv.packages, inv.python_calls)
                    elif fence_lang in SHELL_LANGS:
                        for bline in fence_lines:
                            stripped = bline.strip().lstrip("$").strip()
                            parts = stripped.split()
                            if len(parts) >= 2 and parts[0] in progs:
                                cand = parts[1]
                                if re.match(r"^[a-z][a-z0-9_-]*$", cand):
                                    inv.documented_subcommands.setdefault(cand, rel)
                    in_fence = False
                else:
                    fence_lines.append(line)

    return inv


def _extract_python_calls(
    block: str,
    rel: str,
    start_line: int,
    packages: set[str],
    out_calls: list[dict],
) -> None:
    try:
        tree = ast.parse(block)
    except SyntaxError:
        return
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func_name = ""
        if isinstance(node.func, ast.Name):
            func_name = node.func.id
        elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            if node.func.value.id in packages:
                func_name = node.func.attr
        if not func_name:
            continue
        kwargs = [kw.arg for kw in node.keywords if kw.arg is not None]
        if kwargs:
            out_calls.append(
                {
                    "func": func_name,
                    "kwargs": kwargs,
                    "location": rel,
                    "line": start_line + node.lineno - 1,
                }
            )


def get_changed_files_since(repo_root: Path, git_ref: str) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "diff", "--name-only", f"{git_ref}..HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def scan_git_ref_inventory(
    repo_root: Path,
    src_dir: Path,
    git_ref: str,
    exclude_globs: list[str] | None = None,
    lang: str = "auto",
) -> CodeInventory:
    """Build a CodeInventory at a historical git ref using git cat-file --batch."""
    verify = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--verify", f"{git_ref}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if verify.returncode != 0:
        raise ValueError(f"Invalid git ref for --since: {git_ref}")

    ls_proc = subprocess.run(
        ["git", "-C", str(repo_root), "ls-tree", "-r", "--name-only", git_ref],
        capture_output=True,
        text=True,
        check=False,
    )
    if ls_proc.returncode != 0:
        raise ValueError(f"Failed to list files at git ref: {git_ref}")

    src_rel = src_dir.relative_to(repo_root).as_posix()
    globs = exclude_globs or []
    target_paths: list[str] = []

    for line in ls_proc.stdout.splitlines():
        rel = line.strip()
        if not rel:
            continue
        parts = Path(rel).parts
        if any(p in EXCLUDED_DIRS or p.endswith(".egg-info") for p in parts[:-1]):
            continue
        if globs and _is_excluded(rel, globs):
            continue
        is_py = lang in {"auto", "python"} and rel.endswith(".py")
        is_pkg = lang in {"auto", "js"} and Path(rel).name == "package.json"
        if not (is_py or is_pkg):
            continue
        if src_rel != "." and is_py and not (rel == src_rel or rel.startswith(f"{src_rel}/")):
            continue
        target_paths.append(rel)

    inv = CodeInventory()
    if not target_paths:
        return inv

    batch_input = "\n".join(f"{git_ref}:{p}" for p in target_paths) + "\n"
    cat_proc = subprocess.run(
        ["git", "-C", str(repo_root), "cat-file", "--batch"],
        input=batch_input.encode("utf-8"),
        capture_output=True,
        check=False,
    )
    if cat_proc.returncode != 0:
        return inv

    data = cat_proc.stdout
    offset = 0
    for rel in target_paths:
        nl = data.find(b"\n", offset)
        if nl == -1:
            break
        header = data[offset:nl].decode("utf-8", errors="replace").strip()
        offset = nl + 1
        if header.endswith(" missing"):
            continue
        header_parts = header.split()
        if len(header_parts) < 3:
            break
        size = int(header_parts[-1])
        blob = data[offset : offset + size]
        offset += size + 1  # skip trailing newline after blob

        try:
            content = blob.decode("utf-8")
        except UnicodeDecodeError:
            continue

        if rel.endswith(".py"):
            p = Path(rel)
            is_init = p.name == "__init__.py" and len(p.parts) > 1
            pkg_hint = p.parent.name if is_init else (p.stem if p.parent.as_posix() == src_rel and p.stem not in {"setup", "conftest"} else None)
            _parse_python_source(content, rel, inv, is_pkg_init=is_init, pkg_name_hint=pkg_hint)
        elif Path(rel).name == "package.json":
            try:
                raw = json.loads(content)
            except json.JSONDecodeError:
                continue
            if isinstance(raw, dict):
                _parse_package_json_data(raw, rel, inv)

    return inv


def _make_item(
    kind: str,
    token: str,
    location: str,
    message: str,
    line: int | None = None,
    hint: str = "",
    introduced: str | None = None,
) -> DriftItem:
    rule_id, severity = RULE_META[kind]
    return DriftItem(
        kind=kind,
        token=token,
        location=location,
        message=message,
        rule_id=rule_id,
        severity=severity,
        line=line,
        hint=hint,
        introduced=introduced,
    )


def collect_drift(
    repo_root: Path,
    src_dir: Path | None = None,
    docs_dir: Path | None = None,
    since_ref: str | None = None,
    new_only: bool = False,
    lang: str | None = None,
) -> dict:
    root = repo_root.resolve()
    if not root.is_dir():
        raise ValueError(f"--repo does not exist or is not a directory: {repo_root}")

    cfg = load_repo_config(root)
    eff_src = src_dir if src_dir is not None else (Path(cfg.src_dir) if cfg.src_dir else None)
    eff_docs = docs_dir if docs_dir is not None else (Path(cfg.docs_dir) if cfg.docs_dir else None)
    eff_lang = lang if lang is not None else cfg.lang

    resolved_src = (root / eff_src).resolve() if eff_src else root
    resolved_docs = (root / eff_docs).resolve() if eff_docs else None

    if not _is_within(resolved_src, root) or not resolved_src.is_dir():
        raise ValueError("--src-dir must be an existing directory inside --repo")
    if resolved_docs is not None and not _is_within(resolved_docs, root):
        raise ValueError("--docs-dir must stay inside --repo")

    code_inv = scan_python_code(root, resolved_src, cfg.exclude, eff_lang)
    doc_inv = scan_markdown_docs(root, resolved_docs, code_inv, cfg.exclude, cfg.ignore)
    base_inv = (
        scan_git_ref_inventory(root, resolved_src, since_ref, cfg.exclude, eff_lang)
        if since_ref
        else None
    )

    categories: dict[str, list[DriftItem]] = {
        "missing_from_docs": [],
        "stale_in_docs": [],
        "cli_flag_missing": [],
        "cli_flag_stale": [],
        "cli_subcommand_missing": [],
        "cli_subcommand_stale": [],
        "kwarg_drift": [],
    }

    for sym, rel in sorted(code_inv.exports.items()):
        if sym in doc_inv.ignored_tokens:
            continue
        if sym not in doc_inv.mentioned_symbols:
            meta = code_inv.symbol_meta.get(sym, {})
            sig = meta.get("signature", "")
            doc = meta.get("doc", "")
            hint = f"Document `{sym}{sig}`" + (f" — {doc}" if doc else "")
            intro = None
            if base_inv is not None:
                intro = "pre_existing" if sym in base_inv.exports else "new_in_release"
            categories["missing_from_docs"].append(
                _make_item(
                    "missing_from_docs",
                    sym,
                    rel,
                    f"Exported symbol `{sym}` in {rel} is not documented in README/docs.",
                    line=meta.get("line"),
                    hint=hint,
                    introduced=intro,
                )
            )

    for sym, rel in sorted(doc_inv.explicit_pkg_refs.items()):
        if sym in doc_inv.ignored_tokens:
            continue
        if sym not in code_inv.all_public_defs:
            intro = None
            if base_inv is not None:
                intro = "pre_existing" if sym not in base_inv.all_public_defs else "new_in_release"
            categories["stale_in_docs"].append(
                _make_item(
                    "stale_in_docs",
                    sym,
                    rel,
                    f"Documented symbol `{sym}` in {rel} does not exist in source.",
                    hint=f"Remove `{sym}` from {rel} or add `<!-- docs-drift-ignore: {sym} -->`.",
                    introduced=intro,
                )
            )

    for flag, rel in sorted(code_inv.cli_flags.items()):
        if flag in doc_inv.ignored_tokens or flag in COMMON_NON_APP_FLAGS:
            continue
        if flag not in doc_inv.documented_flags:
            meta = code_inv.flag_meta.get(flag, {})
            help_text = meta.get("help", "")
            hint = f"Document `{flag}`" + (f" ({help_text})" if help_text else "")
            intro = None
            if base_inv is not None:
                intro = "pre_existing" if flag in base_inv.cli_flags else "new_in_release"
            categories["cli_flag_missing"].append(
                _make_item(
                    "cli_flag_missing",
                    flag,
                    rel,
                    f"CLI flag `{flag}` defined in {rel} is missing from README/docs.",
                    line=meta.get("line"),
                    hint=hint,
                    introduced=intro,
                )
            )

    if code_inv.cli_flags:
        for flag, rel in sorted(doc_inv.documented_flags.items()):
            if flag in doc_inv.ignored_tokens:
                continue
            if flag not in code_inv.cli_flags:
                intro = None
                if base_inv is not None:
                    intro = "pre_existing" if (base_inv.cli_flags and flag not in base_inv.cli_flags) else "new_in_release"
                categories["cli_flag_stale"].append(
                    _make_item(
                        "cli_flag_stale",
                        flag,
                        rel,
                        f"Documented CLI flag `{flag}` in {rel} is not defined in code.",
                        hint=f"Remove `{flag}` from {rel} or add `<!-- docs-drift-ignore: {flag} -->`.",
                        introduced=intro,
                    )
                )

    for cmd, rel in sorted(code_inv.cli_subcommands.items()):
        if cmd in doc_inv.ignored_tokens:
            continue
        cmd_alt = cmd.replace("-", "_")
        if (
            cmd not in doc_inv.documented_subcommands
            and cmd_alt not in doc_inv.documented_subcommands
            and cmd not in doc_inv.mentioned_symbols
            and cmd_alt not in doc_inv.mentioned_symbols
        ):
            meta = code_inv.subcommand_meta.get(cmd, {})
            help_text = meta.get("help", "")
            hint = f"Document subcommand `{cmd}`" + (f" ({help_text})" if help_text else "")
            intro = None
            if base_inv is not None:
                intro = "pre_existing" if cmd in base_inv.cli_subcommands else "new_in_release"
            categories["cli_subcommand_missing"].append(
                _make_item(
                    "cli_subcommand_missing",
                    cmd,
                    rel,
                    f"CLI subcommand `{cmd}` defined in {rel} is missing from README/docs.",
                    line=meta.get("line"),
                    hint=hint,
                    introduced=intro,
                )
            )

    if code_inv.cli_subcommands:
        known_cmds = set(code_inv.cli_subcommands) | {c.replace("-", "_") for c in code_inv.cli_subcommands}
        for cmd, rel in sorted(doc_inv.documented_subcommands.items()):
            if cmd in doc_inv.ignored_tokens:
                continue
            if cmd not in known_cmds and cmd.replace("_", "-") not in known_cmds:
                intro = None
                if base_inv is not None:
                    base_cmds = set(base_inv.cli_subcommands) | {c.replace("-", "_") for c in base_inv.cli_subcommands}
                    intro = "pre_existing" if (base_cmds and cmd not in base_cmds) else "new_in_release"
                categories["cli_subcommand_stale"].append(
                    _make_item(
                        "cli_subcommand_stale",
                        cmd,
                        rel,
                        f"Documented CLI subcommand `{cmd}` in {rel} is not defined in code.",
                        hint=f"Remove `{cmd}` from {rel} or add `<!-- docs-drift-ignore: {cmd} -->`.",
                        introduced=intro,
                    )
                )

    seen_kwarg_issues: set[tuple[str, str, int]] = set()
    for call in doc_inv.python_calls:
        fname = call["func"]
        if fname in code_inv.ambiguous_funcs or fname not in code_inv.func_params:
            continue
        fmeta = code_inv.func_params[fname]
        if fmeta["has_var_kw"]:
            continue
        for kw in call["kwargs"]:
            tok = f"{fname}({kw}=...)"
            if tok in doc_inv.ignored_tokens or kw in doc_inv.ignored_tokens:
                continue
            if kw not in fmeta["params"]:
                key = (tok, call["location"], call["line"])
                if key in seen_kwarg_issues:
                    continue
                seen_kwarg_issues.add(key)
                intro = None
                if base_inv is not None:
                    base_f = base_inv.func_params.get(fname)
                    if base_f and not base_f["has_var_kw"] and kw not in base_f["params"]:
                        intro = "pre_existing"
                    else:
                        intro = "new_in_release"
                categories["kwarg_drift"].append(
                    _make_item(
                        "kwarg_drift",
                        tok,
                        call["location"],
                        f"Documented call `{tok}` in {call['location']}:{call['line']} does not match `{fname}{fmeta['signature']}`.",
                        line=call["line"],
                        hint=f"Update call to match `{fname}{fmeta['signature']}` in {fmeta['location']}:{fmeta['line']}.",
                        introduced=intro,
                    )
                )

    if new_only and since_ref:
        for k in categories:
            categories[k] = [i for i in categories[k] if i.introduced == "new_in_release"]

    all_items = [item for items in categories.values() for item in items]
    total = len(all_items)

    summary = {
        "exports_checked": len(code_inv.exports),
        "cli_flags_checked": len(code_inv.cli_flags),
        "cli_subcommands_checked": len(code_inv.cli_subcommands),
        **{k: len(v) for k, v in categories.items()},
        "total_drift": total,
        "status": "PASS" if total == 0 else "DRIFT_DETECTED",
    }
    if since_ref:
        summary["new_in_release"] = sum(1 for i in all_items if i.introduced == "new_in_release")
        summary["pre_existing"] = sum(1 for i in all_items if i.introduced == "pre_existing")

    result = {
        "repo": root.name,
        "packages_detected": sorted(code_inv.packages),
        "docs_scanned": doc_inv.files,
        "summary": summary,
        "drift": {k: [asdict(i) for i in v] for k, v in categories.items()},
    }
    if since_ref:
        result["since_ref"] = since_ref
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
