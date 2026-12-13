# docs-drift-gate

[![CI](https://github.com/MoriMomo/docs-drift-gate/actions/workflows/ci.yml/badge.svg)](https://github.com/MoriMomo/docs-drift-gate/actions/workflows/ci.yml)

docs-drift-gate checks that a project's docs still match its code. For Python it finds exports missing from the docs, names the docs mention that no longer exist, CLI flags and subcommands nobody documented, and examples that pass the wrong keyword arguments. For JavaScript and TypeScript packages it checks the `exports` and `bin` entries in `package.json`, but doesn't read the source. For both it finds broken relative links in Markdown. In pull requests it fails only on problems the branch introduced, and it can give coding agents a suggested fix for each finding.

[Quickstart](#in-your-terminal) · [Pull requests](#in-pull-requests) · [Coding agents](#with-coding-agents) · [Adoption](#adopt-on-an-existing-repo)

<!-- Names in the sample output below come from a test fixture. -->
<!-- docs-drift-ignore: --strict --legacy-mode old_helper -->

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
  README.md:3  old_helper
  ↳ Remove `old_helper` from README.md or add `<!-- docs-drift-ignore: old_helper -->`.

● CLI flags missing (1)
  acme_cli/cli.py:7  --strict
  ↳ Document `--strict` (Fail on warnings)

● Stale CLI flags (1)
  README.md:6  --legacy-mode
  ↳ Remove `--legacy-mode` from README.md or add `<!-- docs-drift-ignore: --legacy-mode -->`.

✗ FAIL — 4 drift findings, 0 doc errors
```

The terminal, CI and agent setups all use the same config and report the same findings:

| Where | Start with |
| :--- | :--- |
| Your terminal | `docs-drift` |
| Pull requests | `uses: MoriMomo/docs-drift-gate@v0.3.0` |
| Coding agents | `npx skills add MoriMomo/docs-drift-gate` (or `docs-drift agent install`) |

## Commands

| Command | What it does |
| :--- | :--- |
| `docs-drift audit` | Scans the old and new versions and fails only on problems the new one added. Compares with the branch point, or with the latest release tag on the default branch. Use `--base` to pick a version yourself. |
| `docs-drift check` | Checks the whole repo: `__all__`, `package.json`, CLI flags and subcommands, kwarg signatures, relative links, and Python fenced blocks. |
| `docs-drift init` | Detects `src/`, `docs/` and `package.json`, then writes `.docs-drift.json`. Add `--dry-run` to preview it, or `--force` to overwrite an existing one. |
| `docs-drift agent install` | Copies `SKILL.md` and the local scripts into `.claude/`, `.agents/`, `.cursor/` and `.gemini/`. |
| `docs-drift schema` | Prints a JSON schema of the commands, flags, output formats and exit codes. |

## Design

- It needs only the Python 3.10+ standard library. There are no third-party dependencies.
- You can add it to an old codebase without fixing existing problems first. `docs-drift audit` fails only on new ones, and `docs-drift check --save-baseline` with `--baseline` sets the current ones aside, including broken links.
- It tells you what it skipped. Files it can't parse, reStructuredText and MDX docs it can only search for names, and repositories with nothing to check are listed as notes.
- Default output is meant for a terminal. `--format json --quiet` gives typed JSON with `fingerprint`, `actions[]` and `next_steps[]` for agents, and `--format md` gives a table you can paste into a PR.
- It makes no network calls and sends no telemetry. It stays inside `--repo`, refuses symlinks and `../` paths, and skips dot-folders such as `.claude/`. `audit` uses a temporary folder for the old version.

## In your terminal

```bash
docs-drift                      # full scan + Markdown link/code validation
docs-drift audit                # gate only on drift introduced by this branch/release
docs-drift init                 # generate .docs-drift.json
docs-drift check --format md    # paste-ready PR comment table
```

Install it from GitHub, or run the script from a checkout:

```bash
pip install git+https://github.com/MoriMomo/docs-drift-gate
# or without installing:
python scripts/docs_drift.py
```

The scanner reads code without running it, so some things are out of reach. [Edge cases](references/edge-cases.md) lists them, along with every config option. `scripts/collect_drift.py` and `scripts/verify_patch.py` are the lower-level scripts. They also accept `--src-dir`, `--docs-dir`, `--lang`, `--since` and `--new-only`, and `collect_drift.py` has `--fail-on-drift`.

## Adopt on an existing repo

1. Run `docs-drift init` to write `.docs-drift.json`. It doesn't touch source or doc files.
2. Run `docs-drift audit` in pull requests. It compares with the commit where the branch left `main` and fails only on new problems.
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
- uses: MoriMomo/docs-drift-gate@v0.3.0
  with:
    command: audit
```

`fetch-depth: 0` matters: `audit` needs the history to find the branch point.

| Exit code | Meaning |
| :---: | :--- |
| `0` | No errors (warnings and notes may still be listed) |
| `1` | Drift or Markdown validation errors found (add `--fail-on-warnings` to fail on warnings too) |
| `2` | Invalid arguments or config (with `--format json`, emits `{"error": true, "message": "...", "exit_code": 2}` on stdout) |

## With coding agents

```bash
npx skills add MoriMomo/docs-drift-gate
```

Or, if you installed the CLI:

```bash
docs-drift agent install --dry-run   # preview detected agent folders
docs-drift agent install             # install into .claude/, .agents/, .cursor/, .gemini/
```

Then ask your agent something like "is the README still accurate?" or "check the docs before I tag this release".

## License

MIT
