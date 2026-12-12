#!/usr/bin/env python3
"""Deterministic verification gate for docs-drift-gate.

Re-runs collect_drift on the repository, validates Markdown relative links and
Python fenced code blocks, supports --baseline regression gating, and emits
JSON or PR-ready Markdown verdicts.

Exit codes:
  0: PASS (zero remaining/new drift and zero doc validation errors)
  1: FAIL (drift or doc validation errors remain)
  2: Invalid repository, arguments, config, or baseline file
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

from collect_drift import FENCE_END_PATTERN, FENCE_START_PATTERN, PYTHON_LANGS, _is_within, collect_drift

MD_LINK_PATTERN = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
EXTERNAL_PREFIXES = ("http://", "https://", "mailto:", "tel:", "data:")


def validate_markdown_docs(repo_root: Path, docs_scanned: list[str]) -> list[dict]:
    """Validate relative local links and Python fenced code blocks in scanned docs."""
    root = repo_root.resolve()
    errors: list[dict] = []

    for rel in docs_scanned:
        md_path = (root / rel).resolve()
        if not _is_within(md_path, root) or not md_path.is_file():
            continue
        try:
            text = md_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        lines = text.splitlines()
        in_fence = False
        fence_lang = ""
        fence_start = 0
        fence_lines: list[str] = []

        for idx, line in enumerate(lines, start=1):
            if not in_fence:
                m_start = FENCE_START_PATTERN.match(line)
                if m_start:
                    in_fence = True
                    fence_lang = m_start.group(1).lower()
                    fence_start = idx + 1
                    fence_lines = []
                    continue

                for m_link in MD_LINK_PATTERN.finditer(line):
                    raw_target = m_link.group(1).strip().strip("<>")
                    if not raw_target or raw_target.startswith("#") or raw_target.startswith(EXTERNAL_PREFIXES):
                        continue
                    path_part = raw_target.split("#", 1)[0]
                    if not path_part:
                        continue
                    resolved = (md_path.parent / path_part).resolve()
                    if not _is_within(resolved, root) or not resolved.exists():
                        errors.append(
                            {
                                "kind": "broken_link",
                                "location": rel,
                                "line": idx,
                                "target": raw_target,
                                "message": f"Broken relative link `{raw_target}` in {rel}:{idx}.",
                            }
                        )
            else:
                if FENCE_END_PATTERN.match(line):
                    if fence_lang in PYTHON_LANGS:
                        block = "\n".join(fence_lines)
                        try:
                            ast.parse(block)
                        except SyntaxError as exc:
                            err_line = fence_start + (exc.lineno or 1) - 1
                            errors.append(
                                {
                                    "kind": "invalid_python_fence",
                                    "location": rel,
                                    "line": err_line,
                                    "target": "python",
                                    "message": f"Invalid Python syntax in {rel}:{err_line}: {exc.msg}.",
                                }
                            )
                    in_fence = False
                else:
                    fence_lines.append(line)

        if in_fence:
            errors.append(
                {
                    "kind": "unclosed_fence",
                    "location": rel,
                    "line": fence_start - 1,
                    "target": fence_lang or "code",
                    "message": f"Unclosed fenced code block starting at {rel}:{fence_start - 1}.",
                }
            )

    return errors


def _load_baseline(baseline_path: Path) -> tuple[set[tuple[str, str, str]], int]:
    if not baseline_path.is_file():
        raise ValueError(f"--baseline file not found: {baseline_path}")
    try:
        data = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid --baseline JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("drift"), dict):
        raise ValueError("--baseline JSON must contain a 'drift' object from collect_drift.py")

    fingerprints: set[tuple[str, str, str]] = set()
    count = 0
    for items in data["drift"].values():
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict) and {"kind", "token", "location"} <= item.keys():
                fingerprints.add((item["kind"], item["token"], item["location"]))
                count += 1
    return fingerprints, count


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

    all_drift = [item for items in verdict["drift"].values() for item in items]
    if all_drift:
        lines.append("### Remaining Drift")
        lines.append("| Rule | Category | Token | Location |")
        lines.append("| :--- | :--- | :--- | :--- |")
        for item in all_drift:
            loc = f"{item['location']}:{item['line']}" if item.get("line") else item["location"]
            lines.append(f"| `{item.get('rule_id', '')}` | `{item['kind']}` | `{item['token']}` | `{loc}` |")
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

        if args.baseline:
            baseline_fps, baseline_count = _load_baseline(Path(args.baseline))
            filtered_drift: dict[str, list[dict]] = {}
            new_count = 0
            for cat, items in report["drift"].items():
                kept = [i for i in items if (i["kind"], i["token"], i["location"]) not in baseline_fps]
                filtered_drift[cat] = kept
                new_count += len(kept)
            remaining = new_count
            drift_out = filtered_drift
        else:
            baseline_count = None
            remaining = report["summary"]["total_drift"]
            drift_out = report["drift"]
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2

    passed = remaining == 0 and len(doc_errors) == 0
    verdict: dict = {
        "gate": "PASS" if passed else "FAIL",
        "remaining_drift": remaining,
        "doc_validation_errors": doc_errors,
        "summary": report["summary"],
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
