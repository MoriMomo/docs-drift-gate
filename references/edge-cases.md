# Edge cases and configuration

## Config file (`.docs-drift.json`)

Put it in the repository root. `docs_drift.py init` writes a starter version.

```json
{
  "src_dir": "packages/core/src",
  "docs_dir": "packages/core/docs",
  "exclude": ["**/generated_*.py", "examples/*", "docs/archive/**"],
  "ignore": ["--legacy-mode", "old_helper"],
  "lang": "auto"
}
```

- `exclude` skips code and doc files.
- `ignore` silences names everywhere. To silence a name from inside a doc, use `<!-- docs-drift-ignore: old_helper, --legacy-mode -->`. That comment also applies to the whole repository.
- In a monorepo, point `src_dir` and `docs_dir` at one package. The root `README.md` is always scanned.

## What `audit` compares with

| Where it runs | Compared with |
| :--- | :--- |
| Feature branch or pull request | The commit where it left the default branch |
| Default branch (`main`, `master`, or the remote default) | The latest release tag |
| A commit that is itself tagged, with no local changes | The release before it |
| No branch point and no tag | Nothing: it does a full scan and says so in `notes[]` |

It scans both versions and reports what only the newer one has, including doc problems and broken links. CI needs the full history (`fetch-depth: 0`) for this.

## Accepting old problems

```bash
python <skill-dir>/scripts/docs_drift.py check --save-baseline drift.json
python <skill-dir>/scripts/docs_drift.py check --baseline drift.json
```

The baseline covers drift and Markdown errors. Moving a problem to another line doesn't make it new.

## What counts as public

- **Exports:** `__all__` in a package's `__init__.py`, in modules it re-exports (`from .core import *`, `__all__ += core.__all__`), and in modules outside any package. `__all__` in other modules inside a package is treated as internal.
- **Flags and subcommands:** everything except helper code. When the repository has a Python package, `scripts/`, `tools/`, `examples/`, `docs/`, `tests/` and files like `noxfile.py` are helpers: their flags may appear in docs but don't have to. If one of those folders is the product, set `src_dir` to it.

## What counts as documented

An export counts when its name appears in backticks (`run`, `run(x)`, `acme.run`), as a heading, in an import, or as a call in a Python example. CamelCase and snake_case names also count in plain text; a plain word such as "run" doesn't. For a flag with several spellings, documenting one is enough.

Generated reference pages count too: mkdocstrings (`::: acme`), Sphinx `automodule` and similar cover the names they render. If the docs generate CLI help (mkdocs-click, sphinx-click, `program-output`), undocumented flags and subcommands are not reported, and `notes[]` says so.

## What is skipped on purpose

- Changelogs, release notes and migration guides may mention removed names and old examples.
- In a repository that builds a docs website (MkDocs, Sphinx, Docusaurus and others), links from `docs/` to pages without a file extension or ending in `.html` are not checked, because only the site build knows them.
- Python examples that use `...` for omitted code, or a comment as the body of a block, are not reported as invalid.
- Flags on another tool's command line. This works best when `pyproject.toml` declares the project's own commands.

## What the scanner can't see

- Names or flags created at runtime, such as `add_argument` in a loop over a dict. It stays quiet about packages that define `__getattr__` or star-import another library.
- Public names that aren't in `__all__`.
- JavaScript and TypeScript source. Only `package.json` `exports` and `bin` are read, so named exports, function signatures and CLI flags are not checked.
- Keyword arguments of methods and classes, functions that take `**kwargs`, and function names defined more than once.
- Problems inside `.rst`, `.mdx` and `.adoc` files. They are only searched for names, so they can show that something is documented but not that it is out of date. `notes[]` says when this applies.
- Links to web pages, and `#anchors`.
- Which command a flag belongs to. If two commands share `--line-length` and one drops it, the docs still look right.

Mention the ones that apply when you report the result.
