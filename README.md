# docs-drift-gate

[![CI](https://github.com/MoriMomo/docs-drift-gate/actions/workflows/ci.yml/badge.svg)](https://github.com/MoriMomo/docs-drift-gate/actions/workflows/ci.yml)

**Keep Python and JS/TS documentation accurate without reading every line.** One command catches missing API exports, stale symbol references, undocumented CLI flags/subcommands, broken kwarg examples, and dead Markdown links. Gates pull requests on new drift only, and feeds exact fixes to coding agents.

[Quickstart](#in-your-terminal) · [Pull requests](#in-pull-requests) · [Coding agents](#with-coding-agents) · [Adoption](#adopt-on-an-existing-repo)

Run it in the root of any repository:

```bash
docs-drift
```

A scan on `tests/fixtures/sample_pkg` looks like this:

```text
$ python scripts/docs_drift.py --repo tests/fixtures/sample_pkg
Docs-Drift scan: 2 exports, 2 flags, 0 subcommands

● Missing from docs (1)
  acme_cli/__init__.py:10  export_report
  ↳ Document `export_report(data: dict) -> str`

● Stale symbol in docs (1)
  README.md  old_helper
  ↳ Remove `old_helper` from README.md or add `<!-- docs-drift-ignore: old_helper -->`.

● CLI flags missing (1)
  acme_cli/cli.py:7  --strict
  ↳ Document `--strict` (Fail on warnings)

● Stale CLI flags (1)
  README.md  --legacy-mode
  ↳ Remove `--legacy-mode` from README.md or add `<!-- docs-drift-ignore: --legacy-mode -->`.

✗ FAIL — 4 drift findings, 0 doc errors
```

`docs-drift` runs in three places with the same config and the same findings:

| Where | Start with |
| :--- | :--- |
| **Your terminal** | `docs-drift` (or `uvx docs-drift-gate`) |
| **Pull requests** | `uses: MoriMomo/docs-drift-gate@v1` |
| **Coding agents** | `docs-drift agent install` (or `npx skills add MoriMomo/docs-drift-gate`) |

## What you get

| Result | Command | Details |
| :--- | :--- | :--- |
| **Gate PRs on new drift only** | `docs-drift audit` | Diffs against base branch or latest tag via `git cat-file --batch` and fails only on newly introduced drift |
| **Full repo & Markdown gate** | `docs-drift check` | Checks `__all__`, `package.json`, CLI flags/subcommands, kwarg signatures, relative links, and Python fenced blocks |
| **Zero-config onboarding** | `docs-drift init` | Detects `src/`, `docs/`, and `package.json` and writes `.docs-drift.json` |
| **One-pass agent setup** | `docs-drift agent install` | Installs `SKILL.md` and local scripts into `.claude/`, `.agents/`, `.cursor/`, and `.gemini/` |
| **Machine-readable contract** | `docs-drift schema` | Outputs JSON schema of commands, flags, formats, and exit codes |

## Why it works in real repos

- **Zero third-party dependencies:** Python 3.10+ standard library only.
- **Safe to add to legacy codebases on day one:** `docs-drift audit` fails only on new drift; `docs-drift check --save-baseline` + `--baseline` lets older debt wait.
- **Made for both humans and coding agents:** Scannable terminal output by default, typed JSON (`--format json --quiet`) with `fingerprint`, `actions[]`, and `next_steps[]`, plus PR-ready Markdown (`--format md`).
- **Runs locally:** Zero network calls, no telemetry, strict `--repo` boundary (blocks symlinks and `../` traversal).

## In your terminal

```bash
docs-drift                      # full scan + Markdown link/code validation
docs-drift audit                # gate only on drift introduced by this branch/release
docs-drift init                 # generate .docs-drift.json
docs-drift check --format md    # paste-ready PR comment table
```

Install locally or run ephemeral:

```bash
pip install -e .                # installs the `docs-drift` CLI
# or without installing:
python3 scripts/docs_drift.py
```

## Adopt on an existing repo

1. Run `docs-drift init` to generate `.docs-drift.json` (changes no source or doc files).
2. Run `docs-drift audit` in pull requests—it compares against `origin/main` (or the latest tag) and fails only on new drift.
3. For full `check` runs, save a baseline once:
   ```bash
   docs-drift check --save-baseline docs-drift-baseline.json
   docs-drift check --baseline docs-drift-baseline.json
   ```
4. Keep intentional migration notes quiet with `<!-- docs-drift-ignore: --legacy-mode -->`.

## In pull requests

```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0
- uses: MoriMomo/docs-drift-gate@v1
  with:
    command: audit
```

| Exit code | Meaning |
| :---: | :--- |
| `0` | Clean (or `audit` has zero new `error`-severity drift) |
| `1` | Drift or Markdown validation errors found (add `--fail-on-warnings` to fail on warnings too) |
| `2` | Invalid arguments or config (with `--format json`, emits `{"error": true, "message": "...", "exit_code": 2}` on stdout) |

## With coding agents

```bash
docs-drift agent install --dry-run   # preview detected agent folders
docs-drift agent install             # install into .claude/, .agents/, .cursor/, .gemini/
```

Or install via the Skills CLI:

```bash
npx skills add MoriMomo/docs-drift-gate
```

## License

MIT
