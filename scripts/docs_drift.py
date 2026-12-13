#!/usr/bin/env python3
"""Unified zero-friction CLI for docs-drift-gate.

Subcommands:
  check (default)  Scan repository for docs drift and validate Markdown links/code
  audit            Gate PR/release on newly introduced drift vs base branch or release tag
  init             Detect project layout and generate .docs-drift.json
  agent install    Install docs-drift-gate skill into detected coding agents
  schema           Print machine-readable CLI schema (commands, flags, exit codes)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from collect_drift import collect_drift, materialize_ref, run_git  # noqa: E402
from markdown_docs import doc_error_key, validate_markdown_docs  # noqa: E402
from verify_patch import format_verdict_markdown, load_baseline  # noqa: E402

SKILL_ROOT = SCRIPTS_DIR.parent
SUBCOMMANDS = {"check", "audit", "init", "agent", "schema"}


def _fingerprint(item: dict) -> str:
    raw = f"{item['kind']}|{item['token']}|{item['location']}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


def _enrich_drift(drift: dict[str, list[dict]]) -> dict[str, list[dict]]:
    enriched: dict[str, list[dict]] = {}
    for cat, items in drift.items():
        new_items = []
        for item in items:
            copy = dict(item)
            copy["fingerprint"] = _fingerprint(item)
            copy["actions"] = [{"type": "edit_doc", "hint": item.get("hint", item["message"])}]
            new_items.append(copy)
        enriched[cat] = new_items
    return enriched


def _git_line(repo_root: Path, *args: str) -> str:
    return (run_git(repo_root, *args) or b"").decode("utf-8", errors="replace").strip()


def _detect_audit_base(repo_root: Path) -> str | None:
    """Pick what `audit` compares with.

    On a feature branch or a pull request: the point where it left the default branch.
    On the default branch or a tag: the previous release tag, because comparing the
    default branch with itself would always pass.
    Returns None when there is nothing to compare with.
    """
    head = _git_line(repo_root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if not head:
        return None

    branch = _git_line(repo_root, "symbolic-ref", "--quiet", "--short", "HEAD")  # empty when detached
    remote_default = _git_line(repo_root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    default_names = {"main", "master", remote_default.removeprefix("origin/")} - {""}
    if branch not in default_names:
        pr_base = os.environ.get("GITHUB_BASE_REF", "")
        candidates = [f"origin/{pr_base}" if pr_base else "", remote_default, "origin/main", "origin/master", "main", "master"]
        for ref in filter(None, candidates):
            merge_base = _git_line(repo_root, "merge-base", "HEAD", ref)
            # A detached HEAD at the merge base is a checked-out tag or default branch.
            if merge_base and (branch or merge_base != head):
                return merge_base

    tag = _git_line(repo_root, "describe", "--tags", "--abbrev=0")
    if tag and _git_line(repo_root, "rev-parse", f"{tag}^{{commit}}") == head:
        # HEAD is the release itself. Unless there are local edits, compare with the one before it.
        if not _git_line(repo_root, "status", "--porcelain"):
            tag = _git_line(repo_root, "describe", "--tags", "--abbrev=0", "HEAD^") or tag
    return tag or None


def _rerun_command(args: argparse.Namespace, mode: str) -> str:
    """Build a command that works from the current folder, however this tool was started."""
    script = Path(__file__).resolve().as_posix()
    started_as_script = Path(sys.argv[0]).name == Path(__file__).name
    parts = [f'{Path(sys.executable).stem} "{script}"' if started_as_script else "docs-drift", mode]
    if args.repo != ".":
        parts.append(f'--repo "{Path(args.repo).as_posix()}"')
    if mode == "audit" and args.base:
        parts.append(f'--base "{args.base}"')
    if getattr(args, "baseline", None):
        parts.append(f'--baseline "{Path(args.baseline).as_posix()}"')
    if args.fail_on_warnings:
        parts.append("--fail-on-warnings")
    return " ".join([*parts, "--format md"])


def _configure_safe_stdio() -> None:
    """Ensure stdout/stderr never raise UnicodeEncodeError on non-UTF-8 pipes."""
    for stream in (sys.stdout, sys.stderr):
        reconfig = getattr(stream, "reconfigure", None)
        if callable(reconfig):
            reconfig(errors="replace")


def _supports_unicode_stdout() -> bool:
    """Return True if stdout encoding can represent CLI status glyphs."""
    enc = getattr(sys.stdout, "encoding", None) or "ascii"
    try:
        "●↳✓✗—".encode(enc)
        return True
    except (LookupError, UnicodeEncodeError):
        return False


def _format_text_report(verdict: dict, quiet: bool = False) -> str:
    use_unicode = _supports_unicode_stdout()
    bullet = "●" if use_unicode else "*"
    arrow = "↳" if use_unicode else "->"
    ok_mark = "✓" if use_unicode else "OK"
    fail_mark = "✗" if use_unicode else "X"
    dash = "—" if use_unicode else "-"

    use_color = sys.stdout.isatty()
    bold = "\033[1m" if use_color else ""
    red = "\033[31m" if use_color else ""
    yellow = "\033[33m" if use_color else ""
    green = "\033[32m" if use_color else ""
    dim = "\033[2m" if use_color else ""
    reset = "\033[0m" if use_color else ""

    lines: list[str] = []
    kind = verdict.get("kind", "check")
    base_ref = verdict.get("base_ref")
    if not quiet:
        if kind == "audit" and base_ref:
            lines.append(f"{bold}Audit scope:{reset} {len(verdict.get('docs_scanned', []))} doc files vs {base_ref[:12]}")
        else:
            s = verdict["summary"]
            lines.append(
                f"{bold}Docs-Drift scan:{reset} {s['exports_checked']} exports, "
                f"{s['cli_flags_checked']} flags, {s['cli_subcommands_checked']} subcommands"
            )
        lines.append("")

    labels = {
        "missing_from_docs": "Missing from docs",
        "stale_in_docs": "Stale symbol in docs",
        "cli_flag_missing": "CLI flags missing",
        "cli_flag_stale": "Stale CLI flags",
        "cli_subcommand_missing": "CLI subcommands missing",
        "cli_subcommand_stale": "Stale CLI subcommands",
        "kwarg_drift": "Kwarg signature drift",
    }

    for cat, items in verdict["drift"].items():
        if not items:
            continue
        lines.append(f"{bold}{bullet} {labels.get(cat, cat)} ({len(items)}){reset}")
        for item in items:
            loc = f"{item['location']}:{item['line']}" if item.get("line") else item["location"]
            sev_color = yellow if item.get("severity") == "warning" else red
            lines.append(f"  {sev_color}{loc}{reset}  {item['token']}")
            if item.get("hint"):
                lines.append(f"  {dim}{arrow} {item['hint']}{reset}")
        lines.append("")

    doc_errs = verdict.get("doc_validation_errors", [])
    if doc_errs:
        lines.append(f"{bold}{bullet} Markdown validation errors ({len(doc_errs)}){reset}")
        for err in doc_errs:
            lines.append(f"  {red}{err['location']}:{err['line']}{reset}  {err['message']}")
        lines.append("")

    lines.extend(f"{yellow}note:{reset} {note}" for note in verdict.get("notes", []))
    rem = verdict["remaining_drift"]
    err_count = len(doc_errs)
    if verdict["gate"] == "PASS":
        extra = ""
        if verdict.get("excluded_pre_existing"):
            extra = f" (excluded {verdict['excluded_pre_existing']} pre-existing findings)"
        lines.append(f"{green}{ok_mark} PASS{reset} {dash} 0 blocking findings{extra}")
    else:
        extra = ""
        if verdict.get("excluded_pre_existing"):
            extra = f" (excluded {verdict['excluded_pre_existing']} pre-existing; run `check` for all)"
        lines.append(f"{red}{fail_mark} FAIL{reset} {dash} {rem} drift findings, {err_count} doc errors{extra}")

    return "\n".join(lines)


def _run_scan(args: argparse.Namespace, mode: str) -> int:
    repo_root = Path(args.repo)
    base_ref = None
    excluded_pre = 0
    old_doc_errors: set[tuple[str, str, str]] = set()
    extra_notes: list[str] = []

    if mode == "audit" and repo_root.is_dir():
        base_ref = args.base or _detect_audit_base(repo_root.resolve())
        if base_ref is None:
            extra_notes.append("No branch point or release tag to compare with, so this was a full scan.")

    if base_ref:
        root = repo_root.resolve()
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp).resolve()
            known_paths = materialize_ref(root, base_ref, snapshot)
            report = collect_drift(repo_root=root, since_ref=base_ref, new_only=True, base_root=snapshot)
            base_errors = validate_markdown_docs(snapshot, report["base_docs_scanned"], known_paths)
        old_doc_errors = {doc_error_key(e) for e in base_errors}
        excluded_pre = report["summary"]["pre_existing"]
    else:
        report = collect_drift(repo_root=repo_root)

    all_doc_errors = validate_markdown_docs(repo_root, report["docs_scanned"])

    if getattr(args, "save_baseline", None):
        out_path = Path(args.save_baseline)
        report["doc_validation_errors"] = all_doc_errors
        out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        count = report["summary"]["total_drift"] + len(all_doc_errors)
        if args.format == "json":
            print(json.dumps({"saved_baseline": str(out_path), "total_findings": count}, indent=2))
        else:
            print(f"Saved baseline ({count} findings) to {out_path}")
        return 0

    baseline_count = None
    drift_out = report["drift"]
    if getattr(args, "baseline", None):
        known_drift, old_doc_errors, baseline_count = load_baseline(Path(args.baseline))
        drift_out = {
            cat: [i for i in items if (i["kind"], i["token"], i["location"]) not in known_drift]
            for cat, items in report["drift"].items()
        }

    doc_errors = [e for e in all_doc_errors if doc_error_key(e) not in old_doc_errors]
    if base_ref:
        excluded_pre += len(all_doc_errors) - len(doc_errors)

    enriched_drift = _enrich_drift(drift_out)
    all_items = [i for items in enriched_drift.values() for i in items]
    blocking_items = all_items if args.fail_on_warnings else [i for i in all_items if i.get("severity") != "warning"]
    passed = len(blocking_items) == 0 and len(doc_errors) == 0

    next_steps = []
    if not passed:
        next_steps.append(_rerun_command(args, mode))
    elif mode == "audit" and excluded_pre > 0:
        next_steps.append(_rerun_command(args, "check"))

    verdict: dict = {
        "kind": mode,
        "gate": "PASS" if passed else "FAIL",
        "remaining_drift": len(all_items),
        "blocking_drift": len(blocking_items),
        "doc_validation_errors": doc_errors,
        "docs_scanned": report["docs_scanned"],
        "notes": extra_notes + report["notes"],
        "summary": report["summary"],
        "drift": enriched_drift,
        "next_steps": next_steps,
    }
    if base_ref:
        verdict["base_ref"] = base_ref
        verdict["excluded_pre_existing"] = excluded_pre
    if baseline_count is not None:
        verdict["baseline_drift_count"] = baseline_count

    if args.format == "json":
        print(json.dumps(verdict, indent=2))
    elif args.format == "md":
        print(format_verdict_markdown(verdict))
    else:
        print(_format_text_report(verdict, quiet=args.quiet))

    return 0 if passed else 1


def _cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.repo).resolve()
    if not root.is_dir():
        raise ValueError(f"--repo does not exist: {args.repo}")

    cfg: dict = {"lang": "auto"}
    if (root / "src").is_dir():
        cfg["src_dir"] = "src"
    if (root / "docs").is_dir():
        cfg["docs_dir"] = "docs"
    cfg["exclude"] = ["**/generated_*.py"]
    cfg["ignore"] = []

    cfg_path = root / ".docs-drift.json"
    if cfg_path.exists() and not args.force and not args.dry_run:
        raise ValueError(".docs-drift.json already exists (pass --force to overwrite)")

    if not args.dry_run:
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

    if args.format == "json":
        print(json.dumps({"written": not args.dry_run, "path": str(cfg_path), "config": cfg}, indent=2))
    else:
        action = "Would write" if args.dry_run else "Wrote"
        print(f"{action} {cfg_path}:\n{json.dumps(cfg, indent=2)}")
    return 0


def _cmd_agent_install(args: argparse.Namespace) -> int:
    root = Path(args.repo).resolve()
    if not root.is_dir():
        raise ValueError(f"--repo does not exist: {args.repo}")

    agent_dirs = [".claude", ".agents", ".cursor", ".gemini"]
    targets = [root / d / "skills" / "docs-drift-gate" for d in agent_dirs if (root / d).is_dir()]
    if not targets:
        targets = [root / ".claude" / "skills" / "docs-drift-gate", root / ".agents" / "skills" / "docs-drift-gate"]

    installed: list[str] = []
    for dest in targets:
        installed.append(str(dest))
        if args.dry_run:
            continue
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SKILL_ROOT / "SKILL.md", dest / "SKILL.md")
        for sub in ("scripts", "references"):
            src_sub = SKILL_ROOT / sub
            dst_sub = dest / sub
            if dst_sub.exists():
                shutil.rmtree(dst_sub)
            shutil.copytree(src_sub, dst_sub, ignore=shutil.ignore_patterns("__pycache__"))

    if args.format == "json":
        print(json.dumps({"dry_run": args.dry_run, "installed_to": installed}, indent=2))
    else:
        prefix = "Would install" if args.dry_run else "Installed"
        for p in installed:
            print(f"{prefix} docs-drift-gate -> {p}")
    return 0


def _cmd_schema() -> int:
    schema = {
        "name": "docs-drift-gate",
        "commands": {
            "check": {"description": "Full repository drift scan + Markdown validation", "flags": ["--baseline", "--save-baseline", "--fail-on-warnings"]},
            "audit": {"description": "Gate on newly introduced drift vs base branch or tag", "flags": ["--base", "--fail-on-warnings"]},
            "init": {"description": "Detect layout and write .docs-drift.json", "flags": ["--dry-run", "--force"]},
            "agent install": {"description": "Install skill into detected coding agents", "flags": ["--dry-run"]},
            "schema": {"description": "Print machine-readable CLI schema"},
        },
        "global_flags": ["--repo", "--format {text,json,md}", "--quiet", "--fail-on-warnings"],
        "exit_codes": {"0": "PASS", "1": "FAIL (drift or doc validation errors)", "2": "Invalid arguments or config"},
    }
    print(json.dumps(schema, indent=2))
    return 0


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=".", help="Path to repository root (default: .)")
    common.add_argument("--format", choices=["text", "json", "md"], default="text", help="Output format")
    common.add_argument("--quiet", action="store_true", help="Suppress headers/banners")
    common.add_argument("--fail-on-warnings", action="store_true", help="Exit 1 on warning-severity findings")

    parser = argparse.ArgumentParser(
        prog="docs-drift",
        parents=[common],
        description="Catch documentation drift before tagging a release or merging a PR.",
    )
    sub = parser.add_subparsers(dest="command")

    p_check = sub.add_parser("check", parents=[common], help="Full drift scan and Markdown validation")
    p_check.add_argument("--baseline", default=None, help="Ignore drift present in baseline JSON")
    p_check.add_argument("--save-baseline", default=None, help="Write current drift JSON to file and exit 0")

    p_audit = sub.add_parser("audit", parents=[common], help="Fail only on newly introduced drift vs base ref")
    p_audit.add_argument("--base", default=None, help="Git ref/tag to diff against (auto-detected if omitted)")

    p_init = sub.add_parser("init", parents=[common], help="Generate .docs-drift.json")
    p_init.add_argument("--dry-run", action="store_true", help="Preview config without writing")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing .docs-drift.json")

    p_agent = sub.add_parser("agent", parents=[common], help="Manage coding agent integrations")
    agent_sub = p_agent.add_subparsers(dest="agent_command")
    p_agent_install = agent_sub.add_parser("install", parents=[common], help="Install skill into detected agents")
    p_agent_install.add_argument("--dry-run", action="store_true", help="Preview install paths")

    sub.add_parser("schema", parents=[common], help="Print machine-readable CLI schema")
    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_safe_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    # Default to `check` when no subcommand is provided
    if not any(tok in SUBCOMMANDS for tok in raw_argv if not tok.startswith("-")):
        if "--help" not in raw_argv and "-h" not in raw_argv:
            raw_argv = ["check", *raw_argv]

    parser = _build_parser()
    args = parser.parse_args(raw_argv)

    try:
        if args.command == "schema":
            return _cmd_schema()
        if args.command == "init":
            return _cmd_init(args)
        if args.command == "agent":
            if args.agent_command == "install":
                return _cmd_agent_install(args)
            parser.parse_args(["agent", "--help"])
            return 2
        if args.command == "audit":
            return _run_scan(args, mode="audit")
        return _run_scan(args, mode="check")
    except UnicodeError:
        raise
    except ValueError as exc:
        if getattr(args, "format", "text") == "json":
            print(json.dumps({"error": True, "message": str(exc), "exit_code": 2}))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
