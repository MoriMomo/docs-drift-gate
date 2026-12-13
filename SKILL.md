---
name: docs-drift-gate
description: Check that README.md and docs/ still match the code, and fix what went out of date. Use this whenever someone is about to tag a release, publish a package or merge a public API change, and whenever they ask things like "is the README up to date?", "I renamed a flag, what docs need changing?", "are the docs still accurate?" or "check for broken links in the docs", even if they never say "docs drift". Scans Python exports, function signatures and argparse/Click/Typer commands and flags, package.json exports and bin, Markdown links and Python examples, then gates on new problems only. Not for prose editing or writing docs from scratch.
---

# Docs-Drift Gate

A local scanner compares the code with the docs and lists every mismatch. Your job is to judge each finding, fix the docs, and re-run the scan. Scanning beats reading because a person or a model skims past a renamed flag; the judging is yours because a static scanner can be wrong.

## Skip this skill for

- Grammar or style edits with no accuracy question.
- Writing documentation for a project that has none.
- Repositories without code.

## 1. Scan

`<skill-dir>` is the folder that contains this SKILL.md. Run from the root of the repository being checked:

```bash
python <skill-dir>/scripts/docs_drift.py audit --format json --quiet
```

Use `python3` if `python` is missing, or `py` on Windows. It needs Python 3.10+ and nothing else.

- `audit` reports only problems introduced since the branch point, or since the last release tag when run on the default branch. Use it for pull requests and releases. Pass `--base v1.2.0` to compare with a specific version.
- `check` reports everything. Use it when someone asks whether the docs are accurate overall.

Exit code 0 means pass, 1 means findings, 2 means bad arguments or config.

Read `notes[]` before you report a pass. It lists files that could not be read, says which checks were limited, and says when there was nothing to check. If nothing was checked, say that instead of "the docs are up to date".

## 2. Judge each finding

| Rule | Meaning |
| :--- | :--- |
| `DDG-001` | An exported name is not mentioned in the docs |
| `DDG-002` | The docs mention a name the code doesn't have |
| `DDG-003` / `DDG-004` | A CLI flag is undocumented / documented but gone |
| `DDG-005` / `DDG-006` | A CLI subcommand is undocumented / documented but gone |
| `DDG-007` | An example passes a keyword argument the function doesn't accept |
| `doc_validation_errors[]` | Broken relative link, unclosed code block, or Python example that doesn't parse |

Each finding shows only the first place a name appears, so search the docs for the rest. Open the source line and the doc line for each finding before editing. The scanner doesn't run the code, so it can't see names created at runtime, and a flag in the docs may belong to another tool.

- **Real drift:** fix the docs. For a rename, change the old name to the new one rather than deleting the passage.
- **False alarm:** leave the docs alone and tell the user. Changing correct docs to satisfy a scanner makes them worse.
- **Deliberate mention of something removed**, such as a migration guide: add `<!-- docs-drift-ignore: --old-flag -->` to that file.
- **The code looks wrong and the docs look right:** ask the user. The fix may belong in the code.

`DDG-004` and `DDG-006` are usually warnings, which don't fail the gate. Check them too, though they are the most likely to be false alarms. `audit` raises them to errors when the old version still had the flag or command, because then it was certainly removed or renamed.

## 3. Check what the scan can't

The scan compares names. A clean scan doesn't mean the sentences around those names are true, so read for the rest yourself:

- **For a branch or release,** read the diff since the base. Look for changed method and class arguments, defaults, allowed values and behavior, and for a flag removed from one command that another still has. Search the docs for each old name.
- **For "is this accurate?",** compare each claim in the docs with the code: allowed values, defaults, short flags (`-F`), which options work together, supported Python versions and dependencies. `pyproject.toml` or `package.json` settles the last two.

Report problems that were there before the change separately, and leave them alone unless the user asked for a full check.

## 4. Fix the docs

Edit only `README.md` and `docs/`, unless the user asks for more. Mention old names you find elsewhere instead of changing them: a CI job, for example, may install an older version that still needs the old flag. Keep the existing headings and tone, and describe behavior you confirmed in the source, not behavior guessed from a name.

## 5. Scan again

Run the command in `next_steps[]` as given. Report a pass only when it exits 0, then summarize using `references/report-template.md`.

Read `references/edge-cases.md` when you need `.docs-drift.json`, a baseline for old problems, a monorepo setup, or the list of things the scanner can't see.
