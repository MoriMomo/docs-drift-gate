# Changelog

## v0.3.0

### Fixed
- **Installs:** `pip install .` no longer crashes with a `RecursionError`, and the package now includes the scripts and `SKILL.md`. `SKILL.md` and `next_steps[]` give commands that work from the scanned repository.
- **Self-scanning:** dot-folders and installed copies of this skill are skipped, so installing it no longer adds findings.
- **`audit` on the default branch** compares with the latest release tag. It used to compare the branch with itself and always pass.
- **`audit` decides what is new** by scanning both versions. It now catches new docs for things that never existed and docs that were deleted, and it no longer fails on broken links that were already there.
- **Accurate docs no longer fail:** `run()` and qualified names, headings, multi-line and aliased imports, file names such as `main.py`, constants, re-exports, submodules, underscore and on/off flags, flag aliases, hidden flags, `package.json` subpaths, code blocks with attributes, doctest examples, blocks inside lists and quotes, and root-relative or percent-encoded links.
- **False alarms found by scanning real projects** (httpx, pipx, mkdocs, black, typer, rich-cli): `__all__` in internal modules, flags of helper scripts and tests, names written without backticks, generated API and CLI reference pages, changelogs, links that only a docs website can resolve, other tools' flags, terminal output, and abbreviated Python examples.
- **Files with a byte order mark** are scanned instead of skipped.

### Added
- Exports added with `__all__ +=`, `.append()`, `.extend()` or list addition.
- Typer options named after their parameter.
- `notes[]` in the JSON output, for files that couldn't be read and scans with nothing to check.
- `.rst`, `.mdx` and `.adoc` files are searched for documented names.
- Line numbers on stale-name findings.
- `base` input for the GitHub Action. Inputs are now passed through the environment.

### Changed
- `SKILL.md` tells agents what to check by reading, since the scan only compares names.
- `audit` fails when the docs still mention a flag or subcommand that this change removed. That used to be a warning.
- `--save-baseline` also records Markdown errors.
- `verify_patch.py` no longer fails on warnings, matching `docs_drift.py`.
- The Python package is now `docs_drift_gate` (was `docs_drift`).
- JS/TS support is described as what it is: `package.json` only.

## v0.2.0

### Added
- **Git-tag AST diffing (`--since`, `--new-only`)**: Uses `git cat-file --batch` to compare `__all__`, CLI flags, subcommands, and signatures at a target git tag vs. `HEAD`, classifying findings as `new_in_release` vs. `pre_existing`.
- **CLI subcommand detection**: Extracts `argparse` `add_parser()`, `@click.command()`, and `@app.command()` (Typer) subcommands and reports `cli_subcommand_missing` (`DDG-005`) and `cli_subcommand_stale` (`DDG-006`).
- **Function signature & kwarg drift (`DDG-007`)**: Parses Python fenced code blocks in Markdown and flags keyword arguments that no longer match the AST signature (skipping `**kwargs` functions).
- **Inline remediation hints**: Adds `rule_id`, `severity`, `line`, and `hint` (with signature, docstring, or `help=` text) to each finding.
- **Optional JS/TS `package.json` support (`--lang auto|python|js`)**: Extracts `exports` and `bin` entries when `package.json` is present.
- **Repo-level config (`.docs-drift.json`)**: Supports pinning `src_dir`, `docs_dir`, `exclude`, `ignore`, and `lang` while preserving zero-config defaults.
- **Finish Gate upgrades (`scripts/verify_patch.py`)**: Added `--baseline drift.json`, Markdown relative link & Python fenced block validation, `--format md` PR comment output, and exit code `2` on invalid repo/args.
- **Tests & CI**: Added Click/Typer/git/monorepo/package.json/adversarial boundary tests, static security self-audit, and GitHub Actions matrix (Python 3.10–3.13 on Ubuntu & Windows).

## v0.1.0

- Initial `docs-drift-gate` scaffold with Python `__all__` and CLI flag drift scanning.
