#!/usr/bin/env python3
"""Finish gate: load baselines, format verdicts, and re-run the scan.

`docs_drift.py check` is the main entry point. This script stays for callers that
need --src-dir, --docs-dir or --since.

Exit codes:
  0: PASS (no blocking drift and no doc validation errors)
  1: FAIL
  2: Invalid repository, arguments, config, or baseline file
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from collect_drift import collect_drift  # noqa: E402
from markdown_docs import doc_error_key, validate_markdown_docs  # noqa: E402


def load_baseline(baseline_path: Path) -> tuple[set[tuple[str, str, str]], set[tuple[str, str, str]], int]:
    """Return the known drift, the known doc errors, and how many findings were saved."""
    if not baseline_path.is_file():
        raise ValueError(f"--baseline file not found: {baseline_path}")
    try:
        data = json.loads(baseline_path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid --baseline JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("drift"), dict):
        raise ValueError("--baseline JSON must contain a 'drift' object from `check --save-baseline`")

    drift: set[tuple[str, str, str]] = set()
    count = 0
    for items in data["drift"].values():
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and {"kind", "token", "location"} <= item.keys():
                drift.add((item["kind"], item["token"], item["location"]))
                count += 1
    errors = [e for e in data.get("doc_validation_errors") or [] if isinstance(e, dict)]
    return drift, {doc_error_key(e) for e in errors}, count + len(errors)


def format_verdict_markdown(verdict: dict) -> str:
    gate = verdict["gate"]
    s = verdict["summary"]
    lines = [
        f"## Docs-Drift Gate: **{gate}**",
        "",
    ]

    if "baseline_drift_count" in verdict:
        lines.extend(
            [
                "| Metric | Before (Baseline) | After (Current) | New Drift |",
                "| :--- | :---: | :---: | :---: |",
                f"| Total Drift | {verdict['baseline_drift_count']} | {s['total_drift']} | {verdict['remaining_drift']} |",
                f"| Doc Validation Errors | - | {len(verdict['doc_validation_errors'])} | {len(verdict['doc_validation_errors'])} |",
                "",
            ]
        )
    else:
        lines.extend(
            [
                "| Check | Count |",
                "| :--- | :---: |",
                f"| Exports checked | {s['exports_checked']} |",
                f"| CLI flags checked | {s['cli_flags_checked']} |",
                f"| CLI subcommands checked | {s['cli_subcommands_checked']} |",
                f"| Remaining drift | {verdict['remaining_drift']} |",
                f"| Doc validation errors | {len(verdict['doc_validation_errors'])} |",
                "",
            ]
        )

    lines.extend(f"> {note}\n" for note in verdict.get("notes", []))

    all_drift = [item for items in verdict["drift"].values() for item in items]
    if all_drift:
        lines.append("### Remaining Drift")
        lines.append("| Rule | Severity | Category | Token | Location |")
        lines.append("| :--- | :--- | :--- | :--- | :--- |")
        for item in all_drift:
            loc = f"{item['location']}:{item['line']}" if item.get("line") else item["location"]
            lines.append(f"| `{item.get('rule_id', '')}` | {item.get('severity', 'error')} | `{item['kind']}` | `{item['token']}` | `{loc}` |")
        lines.append("")

    if verdict["doc_validation_errors"]:
        lines.append("### Markdown Validation Errors")
        for err in verdict["doc_validation_errors"]:
            lines.append(f"- `{err['kind']}` at `{err['location']}:{err['line']}`: {err['message']}")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfig = getattr(stream, "reconfigure", None)
        if callable(reconfig):
            reconfig(errors="replace")
    parser = argparse.ArgumentParser(description="Verify that all documentation drift is resolved.")
    parser.add_argument("--repo", default=".", help="Path to repository root (default: .)")
    parser.add_argument("--src-dir", default=None, help="Optional relative source subdirectory")
    parser.add_argument("--docs-dir", default=None, help="Optional relative docs subdirectory")
    parser.add_argument("--since", default=None, help="Optional git tag/ref for AST diffing")
    parser.add_argument("--new-only", action="store_true", help="With --since, gate only on new_in_release")
    parser.add_argument("--lang", choices=["auto", "python", "js"], default=None, help="Language mode")
    parser.add_argument("--baseline", default=None, help="Optional baseline drift.json to allow legacy drift")
    parser.add_argument("--format", choices=["json", "md"], default="json", help="Output format")
    args = parser.parse_args(argv)

    try:
        repo_root = Path(args.repo)
        report = collect_drift(
            repo_root=repo_root,
            src_dir=Path(args.src_dir) if args.src_dir else None,
            docs_dir=Path(args.docs_dir) if args.docs_dir else None,
            since_ref=args.since,
            new_only=args.new_only,
            lang=args.lang,
        )
        doc_errors = validate_markdown_docs(repo_root, report["docs_scanned"])
        drift_out = report["drift"]
        baseline_count = None
        if args.baseline:
            known_drift, known_errors, baseline_count = load_baseline(Path(args.baseline))
            drift_out = {
                cat: [i for i in items if (i["kind"], i["token"], i["location"]) not in known_drift]
                for cat, items in report["drift"].items()
            }
            doc_errors = [e for e in doc_errors if doc_error_key(e) not in known_errors]
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2

    remaining_items = [i for items in drift_out.values() for i in items]
    remaining = len(remaining_items)
    # Same rule as docs_drift.py: warnings are reported but don't block.
    passed = not doc_errors and all(i["severity"] == "warning" for i in remaining_items)
    verdict: dict = {
        "gate": "PASS" if passed else "FAIL",
        "remaining_drift": remaining,
        "doc_validation_errors": doc_errors,
        "summary": report["summary"],
        "notes": report["notes"],
        "drift": drift_out,
    }
    if baseline_count is not None:
        verdict["baseline_drift_count"] = baseline_count

    if args.format == "md":
        print(format_verdict_markdown(verdict))
    else:
        print(json.dumps(verdict, indent=2))

    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
