import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from collect_drift import collect_drift  # noqa: E402


def _run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)


class TestAdvancedDrift(unittest.TestCase):
    def test_click_typer_subcommands_and_hints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            pkg = repo / "mycli"
            pkg.mkdir()
            (pkg / "__init__.py").write_text(
                '__all__ = ["run_job"]\n\n'
                'def run_job(target: str, dry_run: bool = False) -> dict:\n'
                '    """Execute the target job safely."""\n'
                '    return {"target": target, "dry_run": dry_run}\n',
                encoding="utf-8",
            )
            (pkg / "click_cli.py").write_text(
                "import click\n\n"
                "@click.group()\n"
                "def cli():\n"
                "    pass\n\n"
                "@cli.command('deploy')\n"
                "@click.option('--env', help='Target environment')\n"
                "def deploy_cmd():\n"
                '    """Deploy artifacts to target."""\n'
                "    pass\n",
                encoding="utf-8",
            )
            (pkg / "typer_cli.py").write_text(
                "import typer\n"
                "app = typer.Typer(name='mycli')\n\n"
                "@app.command()\n"
                "def sync_state(force: bool = typer.Option(False, '--force', help='Force sync')):\n"
                '    """Sync remote state."""\n'
                "    pass\n",
                encoding="utf-8",
            )
            (repo / "README.md").write_text(
                "# mycli\n\n"
                "```bash\n"
                "mycli deploy --env prod\n"
                "mycli legacy-cmd\n"
                "```\n",
                encoding="utf-8",
            )

            report = collect_drift(repo)
            self.assertEqual([i["token"] for i in report["drift"]["missing_from_docs"]], ["run_job"])
            self.assertEqual(report["drift"]["missing_from_docs"][0]["rule_id"], "DDG-001")
            self.assertIn("Execute the target job safely.", report["drift"]["missing_from_docs"][0]["hint"])
            self.assertIsInstance(report["drift"]["missing_from_docs"][0]["line"], int)

            self.assertEqual([i["token"] for i in report["drift"]["cli_flag_missing"]], ["--force"])
            self.assertEqual(report["drift"]["cli_flag_missing"][0]["rule_id"], "DDG-003")
            self.assertIn("Force sync", report["drift"]["cli_flag_missing"][0]["hint"])

            self.assertEqual([i["token"] for i in report["drift"]["cli_subcommand_missing"]], ["sync-state"])
            self.assertEqual(report["drift"]["cli_subcommand_missing"][0]["rule_id"], "DDG-005")

            self.assertEqual([i["token"] for i in report["drift"]["cli_subcommand_stale"]], ["legacy-cmd"])
            self.assertEqual(report["drift"]["cli_subcommand_stale"][0]["rule_id"], "DDG-006")
            self.assertEqual(report["drift"]["cli_subcommand_stale"][0]["severity"], "warning")

    def test_kwarg_drift_and_varkw_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            pkg = repo / "cfg"
            pkg.mkdir()
            (pkg / "__init__.py").write_text(
                '__all__ = ["parse_cfg", "flex_cfg"]\n\n'
                "def parse_cfg(path: str, strict: bool = False) -> dict:\n"
                "    return {}\n\n"
                "def flex_cfg(path: str, **kwargs) -> dict:\n"
                "    return {}\n",
                encoding="utf-8",
            )
            (repo / "README.md").write_text(
                "# cfg\n\n"
                "Use `parse_cfg` and `flex_cfg`:\n\n"
                "```python\n"
                "parse_cfg(path='a.yml', old_param=True)\n"
                "flex_cfg(path='a.yml', anything_goes=123)\n"
                "```\n",
                encoding="utf-8",
            )

            report = collect_drift(repo)
            kw_items = report["drift"]["kwarg_drift"]
            self.assertEqual(len(kw_items), 1)
            self.assertEqual(kw_items[0]["token"], "parse_cfg(old_param=...)")
            self.assertEqual(kw_items[0]["rule_id"], "DDG-007")
            self.assertEqual(kw_items[0]["line"], 6)

    def test_git_tag_diffing_since_and_new_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _run(["git", "init"], cwd=repo)
            _run(["git", "config", "user.email", "test@example.com"], cwd=repo)
            _run(["git", "config", "user.name", "Tester"], cwd=repo)

            pkg = repo / "app"
            pkg.mkdir()
            (pkg / "__init__.py").write_text('__all__ = ["legacy_fn"]\n\ndef legacy_fn():\n    pass\n', encoding="utf-8")
            (repo / "README.md").write_text("# app\n", encoding="utf-8")
            _run(["git", "add", "."], cwd=repo)
            _run(["git", "commit", "-m", "v0.1.0"], cwd=repo)
            _run(["git", "tag", "v0.1.0"], cwd=repo)

            (pkg / "__init__.py").write_text(
                '__all__ = ["legacy_fn", "new_fn"]\n\ndef legacy_fn():\n    pass\n\ndef new_fn():\n    pass\n',
                encoding="utf-8",
            )
            _run(["git", "add", "."], cwd=repo)
            _run(["git", "commit", "-m", "add new_fn"], cwd=repo)

            full = collect_drift(repo, since_ref="v0.1.0")
            by_tok = {i["token"]: i for i in full["drift"]["missing_from_docs"]}
            self.assertEqual(by_tok["legacy_fn"]["introduced"], "pre_existing")
            self.assertEqual(by_tok["new_fn"]["introduced"], "new_in_release")
            self.assertEqual(full["summary"]["pre_existing"], 1)
            self.assertEqual(full["summary"]["new_in_release"], 1)

            new_only = collect_drift(repo, since_ref="v0.1.0", new_only=True)
            self.assertEqual([i["token"] for i in new_only["drift"]["missing_from_docs"]], ["new_fn"])
            self.assertEqual(new_only["summary"]["total_drift"], 1)

    def test_package_json_and_repo_config_monorepo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / ".docs-drift.json").write_text(
                json.dumps(
                    {
                        "src_dir": "packages/core/src",
                        "docs_dir": "packages/core/docs",
                        "exclude": ["**/ignored_*.py"],
                        "ignore": ["ignored_export"],
                        "lang": "auto",
                    }
                ),
                encoding="utf-8",
            )
            src = repo / "packages" / "core" / "src" / "corepkg"
            src.mkdir(parents=True)
            (src / "__init__.py").write_text('__all__ = ["core_api", "ignored_export"]\n', encoding="utf-8")
            (src / "ignored_mod.py").write_text('__all__ = ["secret_mod"]\n', encoding="utf-8")

            docs = repo / "packages" / "core" / "docs"
            docs.mkdir(parents=True)
            (docs / "guide.md").write_text("# Guide\nUse `core_api`.\n", encoding="utf-8")

            (repo / "package.json").write_text(
                json.dumps(
                    {
                        "name": "@acme/core",
                        "bin": {"acme-core": "bin/cli.js"},
                        "exports": {".": "./dist/index.js", "./utils": "./dist/utils.js"},
                    }
                ),
                encoding="utf-8",
            )
            (repo / "README.md").write_text("# Root\nRun `acme-core`.\n", encoding="utf-8")

            report = collect_drift(repo)
            self.assertEqual([i["token"] for i in report["drift"]["missing_from_docs"]], ["utils"])

    def test_verify_patch_baseline_markdown_links_and_format_md(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            pkg = repo / "pkg"
            pkg.mkdir()
            (pkg / "__init__.py").write_text('__all__ = ["old_undoc", "new_api"]\n', encoding="utf-8")
            (repo / "README.md").write_text("# pkg\n", encoding="utf-8")

            # Save baseline with only old_undoc
            baseline = repo / "baseline.json"
            baseline.write_text(
                json.dumps(
                    {
                        "drift": {
                            "missing_from_docs": [
                                {"kind": "missing_from_docs", "token": "old_undoc", "location": "pkg/__init__.py"}
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )

            # Fails because new_api is not in baseline
            fail_proc = _run(
                [sys.executable, str(SCRIPTS / "verify_patch.py"), "--repo", str(repo), "--baseline", str(baseline), "--format", "md"]
            )
            self.assertEqual(fail_proc.returncode, 1)
            self.assertIn("Docs-Drift Gate: **FAIL**", fail_proc.stdout)
            self.assertIn("new_api", fail_proc.stdout)

            # Document new_api, but introduce a broken link and invalid Python fence
            (repo / "README.md").write_text(
                "# pkg\nUse `new_api`.\nSee [missing](docs/nope.md).\n\n```python\ndef broken(:\n```\n",
                encoding="utf-8",
            )
            bad_doc_proc = _run(
                [sys.executable, str(SCRIPTS / "verify_patch.py"), "--repo", str(repo), "--baseline", str(baseline)]
            )
            self.assertEqual(bad_doc_proc.returncode, 1)
            verdict = json.loads(bad_doc_proc.stdout)
            err_kinds = {e["kind"] for e in verdict["doc_validation_errors"]}
            self.assertEqual(err_kinds, {"broken_link", "invalid_python_fence"})

            # Fix docs cleanly; legacy old_undoc in baseline is allowed -> PASS
            (repo / "README.md").write_text(
                "# pkg\nUse `new_api`.\n\n```python\nx = 1\n```\n",
                encoding="utf-8",
            )
            pass_proc = _run(
                [sys.executable, str(SCRIPTS / "verify_patch.py"), "--repo", str(repo), "--baseline", str(baseline), "--format", "md"]
            )
            self.assertEqual(pass_proc.returncode, 0)
            self.assertIn("Docs-Drift Gate: **PASS**", pass_proc.stdout)

    def test_adversarial_boundaries_and_corrupt_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            (repo / "good.py").write_text('__all__ = ["ok"]\n', encoding="utf-8")
            (repo / "bad_utf8.py").write_bytes(b"\xff\xfe\x00\x80")
            (repo / "bad_syntax.py").write_text("def broken(:\n", encoding="utf-8")
            (repo / "README.md").write_text("# repo\nUse `ok`.\n", encoding="utf-8")

            report = collect_drift(repo)
            self.assertEqual(report["summary"]["total_drift"], 0)

            with self.assertRaises(ValueError):
                collect_drift(repo, src_dir=Path("../outside"))
            with self.assertRaises(ValueError):
                collect_drift(repo, docs_dir=Path("../outside"))

            bad_cli = _run(
                [sys.executable, str(SCRIPTS / "verify_patch.py"), "--repo", str(repo), "--src-dir", "../outside"]
            )
            self.assertEqual(bad_cli.returncode, 2)

            # Symlink escape test (when OS allows creating symlinks)
            outside = Path(tmp) / "outside_secret.py"
            outside.write_text('__all__ = ["leaked_secret"]\n', encoding="utf-8")
            link_path = repo / "escape.py"
            try:
                os.symlink(outside, link_path)
            except (OSError, NotImplementedError):
                pass
            else:
                sym_report = collect_drift(repo)
                self.assertEqual(sym_report["summary"]["total_drift"], 0)

    def test_static_security_audit(self) -> None:
        forbidden_modules = {"urllib", "requests", "socket", "http", "ftplib", "smtplib", "ssl"}
        for script in SCRIPTS.glob("*.py"):
            source = script.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=str(script))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split(".")[0], forbidden_modules, f"Network import in {script.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split(".")[0], forbidden_modules, f"Network import in {script.name}")
                elif isinstance(node, ast.Call):
                    for kw in node.keywords:
                        if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                            self.fail(f"shell=True found in {script.name}")

        skill_md = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        parts = skill_md.split("---", 2)
        self.assertGreaterEqual(len(parts), 3)
        fm = parts[1].strip().splitlines()
        keys = {line.split(":", 1)[0].strip() for line in fm if ":" in line}
        self.assertEqual(keys, {"name", "description"})
        self.assertNotIn("allowed-tools", skill_md)
        desc_line = [line for line in fm if line.startswith("description:")][0]
        self.assertLessEqual(len(desc_line.split(":", 1)[1].strip()), 1024)


if __name__ == "__main__":
    unittest.main()
