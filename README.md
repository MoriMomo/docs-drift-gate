# docs-drift-gate

[![CI](https://github.com/MoriMomo/docs-drift-gate/actions/workflows/ci.yml/badge.svg)](https://github.com/MoriMomo/docs-drift-gate/actions/workflows/ci.yml)

docs-drift-gate checks that the docs for a Python or JS/TS project still match the code. It finds API exports missing from the docs, symbols the docs mention that no longer exist, CLI flags and subcommands nobody documented, kwarg examples that no longer match the signature, and broken Markdown links. In pull requests it fails only on drift the branch introduced, and it can give coding agents the exact fix for each finding.

[Quickstart](#in-your-terminal) · [Pull requests](#in-pull-requests) · [Coding agents](#with-coding-agents) · [Adoption](#adopt-on-an-existing-repo)

Run it in the root of any repository:

```bash
docs-drift
```

Here is a scan of `tests/fixtures/sample_pkg`:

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

The terminal, CI and agent setups all use the same config and report the same findings:

| Where | Start with |
| :--- | :--- |
| Your terminal | `docs-drift` (or `uvx docs-drift-gate`) |
| Pull requests | `uses: MoriMomo/docs-drift-gate@v1` |
| Coding agents | `docs-drift agent install` (or `npx skills add MoriMomo/docs-drift-gate`) |

## Commands

| Command | What it does |
| :--- | :--- |
| `docs-drift audit` | Compares against the base branch or latest tag (via `git cat-file --batch`) and fails only on drift the change introduced. |
| `docs-drift check` | Checks the whole repo: `__all__`, `package.json`, CLI flags and subcommands, kwarg signatures, relative links, and Python fenced blocks. |
| `docs-drift init` | Detects `src/`, `docs/` and `package.json`, then writes `.docs-drift.json`. |
| `docs-drift agent install` | Copies `SKILL.md` and the local scripts into `.claude/`, `.agents/`, `.cursor/` and `.gemini/`. |
| `docs-drift schema` | Prints a JSON schema of the commands, flags, output formats and exit codes. |

## Design

- It needs only the Python 3.10+ standard library. There are no third-party dependencies.
- You can add it to an old codebase without fixing existing drift first. `docs-drift audit` fails only on new drift, and `docs-drift check --save-baseline` with `--baseline` sets the current debt aside.
- Default output is meant for a terminal. `--format json --quiet` gives typed JSON with `fingerprint`, `actions[]` and `next_steps[]` for agents, and `--format md` gives a table you can paste into a PR.
- It makes no network calls and sends no telemetry. It stays inside `--repo` and refuses symlinks and `../` paths.

## In your terminal

```bash
docs-drift                      # full scan + Markdown link/code validation
docs-drift audit                # gate only on drift introduced by this branch/release
docs-drift init                 # generate .docs-drift.json
docs-drift check --format md    # paste-ready PR comment table
```

Install it, or run the script directly:

```bash
pip install -e .                # installs the `docs-drift` CLI
# or without installing:
python3 scripts/docs_drift.py
```

## Adopt on an existing repo

1. Run `docs-drift init` to write `.docs-drift.json`. It doesn't touch source or doc files.
2. Run `docs-drift audit` in pull requests. It compares against `origin/main` (or the latest tag) and fails only on new drift.
3. For full `check` runs, save a baseline once:
   ```bash
   docs-drift check --save-baseline docs-drift-baseline.json
   docs-drift check --baseline docs-drift-baseline.json
   ```
4. To silence a reference you're keeping on purpose, such as a migration note, add `<!-- docs-drift-ignore: --legacy-mode -->`.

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

You can also install it with the Skills CLI:

```bash
npx skills add MoriMomo/docs-drift-gate
```

## License

MIT