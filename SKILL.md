---
name: docs-drift-gate
description: Verify release readiness and catch docs drift before tagging a release or merging public API changes. Runs deterministic local AST and Markdown scanners to compare public API exports, function signatures/kwargs, CLI flags, and subcommands (plus optional package.json exports/bin) against README.md and docs/, guides minimal doc patches, and runs a finish gate to confirm zero new drift and valid Markdown links.
---

# Docs-Drift Gate

Audit a repository for documentation drift before cutting a release or merging a public API change. Run the deterministic scanner first—never eyeball files—patch only confirmed drift, and pass the finish gate before reporting done.

## When NOT to Activate

Do **not** use this skill for:
- Grammar, spelling, or prose style rewrites unrelated to code-to-docs accuracy.
- Greenfield documentation generation from scratch for a repo with no `README.md` or `docs/`.
- Non-code repositories (pure notes, design docs, or marketing sites).

## Workflow

### 1. Run one command
From the repository root (use `audit` for PRs/releases to gate only on new drift, or `check` for a full scan):

```bash
python3 scripts/docs_drift.py audit --format json --quiet
```

- Do **not** edit any files before reading the JSON output.
- If `gate` is `"PASS"`, report **PASS** and stop.

### 2. Triage findings using inline `actions[]` and `hint`
Each finding includes `rule_id`, `severity`, `line`, `fingerprint`, and `hint`:

- `missing_from_docs` (`DDG-001`): Public `__all__` or `package.json` export absent from docs.
- `stale_in_docs` (`DDG-002`): Documented `from pkg import ...` or `` `pkg.sym` `` missing in code.
- `cli_flag_missing` (`DDG-003`) / `cli_flag_stale` (`DDG-004`): `argparse`/Click/Typer `--flag` drift.
- `cli_subcommand_missing` (`DDG-005`) / `cli_subcommand_stale` (`DDG-006`): `add_parser`/`@click.command`/`@app.command` drift.
- `kwarg_drift` (`DDG-007`): Documented Python call `fn(old_kw=...)` mismatches the AST signature.

Read `references/edge-cases.md` **only** for `.docs-drift.json`, `--baseline` gating, re-exports, dynamic CLIs, or monorepo scoping.

### 3. Propose and apply minimal doc patches
- Edit **documentation only** (`README.md`, `docs/**/*.md`). Never alter source code to match stale docs unless explicitly asked.
- Preserve existing headings and tone; use `<!-- docs-drift-ignore: <token> -->` for intentional migration notes.
- Present results using `references/report-template.md`.

### 4. Run the finish gate
Run the command listed in `next_steps[]` (or `check`):

```bash
python3 scripts/docs_drift.py check --format md
```

- Use `--baseline drift.json` (or `audit`) to allow legacy drift while failing on new drift.
- Report **PASS** only when the gate exits `0` (zero blocking drift and zero broken local Markdown links or invalid Python fenced blocks).

## Guardrails

- **Local-only:** Stdlib-only, zero network calls, strict `--repo` boundary (rejects symlinks and `../` traversal).
- **Private symbols excluded:** `_`-prefixed names are ignored; never document private helpers.
- **No fabricated behavior:** Use the scanner's `hint` or inspect the exact source line before describing any symbol or flag.
