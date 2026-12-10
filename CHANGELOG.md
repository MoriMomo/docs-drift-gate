# Changelog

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
