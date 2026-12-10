# Edge Cases & Scoping Rules

Load this reference only when `collect_drift.py` flags ambiguous symbols, legacy debt, or non-standard layouts.

## 1. Repo-level config (`.docs-drift.json`)
Place `.docs-drift.json` at the repository root to pin defaults without repeating flags:

```json
{
  "src_dir": "packages/core/src",
  "docs_dir": "packages/core/docs",
  "exclude": ["**/generated_*.py", "docs/archive/**"],
  "ignore": ["--legacy-mode", "old_helper"],
  "lang": "auto"
}
```

CLI flags (`--src-dir`, `--docs-dir`, `--lang`) override `.docs-drift.json`.

## 2. Legacy drift & release gating (`--since` and `--baseline`)
- **Tag diffing:** `python3 scripts/collect_drift.py --repo . --since v0.1.0 --new-only` uses `git cat-file --batch` to compare `v0.1.0` against `HEAD` and reports only `new_in_release` drift.
- **Baseline gate:** Save a pre-change scan (`collect_drift.py --repo . > drift.json`), patch only your PR's drift, and run `verify_patch.py --repo . --baseline drift.json`. It exits `0` if zero new drift and zero broken Markdown links/Python fences were introduced.

## 3. JS/TS `package.json` support (`--lang auto|js`)
When `--lang auto` detects `package.json` in `--repo` or `--src-dir` (or when `--lang js` is passed), `bin` commands and `exports` subpath keys (excluding `"."`) are checked against `README.md` and `docs/`.

## 4. `kwarg_drift` caveats
- Only top-level public `def`/`async def` functions with unambiguous names are checked against ` ```python ` / ` ```py ` blocks.
- Functions accepting `**kwargs` are skipped to avoid false positives.

## 5. Intentionally documented removed symbols
If `docs/migration.md` intentionally references a removed flag or symbol, add an inline HTML comment in that file:

```markdown
<!-- docs-drift-ignore: --legacy-mode, old_helper -->
```

## 6. Dynamic CLI flags
Flags generated dynamically at runtime (for example, looping over a dict to call `add_argument`) are invisible to static AST parsing. Note this limitation in your verdict instead of guessing.
