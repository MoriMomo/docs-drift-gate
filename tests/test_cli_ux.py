import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "docs_drift.py"
FIXTURE = ROOT / "tests" / "fixtures" / "sample_pkg"


def _run(
    args: list[str],
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    encoding: str | None = None,
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding=encoding,
        errors="replace" if encoding else None,
        check=False,
    )


class TestDocsDriftCliUx(unittest.TestCase):
    def test_default_zero_flag_run_and_schema(self) -> None:
        proc = _run(["--repo", str(FIXTURE)])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Missing from docs", proc.stdout)
        self.assertRegex(proc.stdout, r"(?:✗|X) FAIL")

        schema_proc = _run(["schema"])
        self.assertEqual(schema_proc.returncode, 0)
        schema = json.loads(schema_proc.stdout)
        self.assertIn("audit", schema["commands"])
        self.assertIn("agent install", schema["commands"])

    def test_audit_auto_detects_git_tag_and_excludes_pre_existing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init"], cwd=repo, capture_output=True, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, capture_output=True, check=True)
            subprocess.run(["git", "config", "user.name", "T"], cwd=repo, capture_output=True, check=True)

            pkg = repo / "app"
            pkg.mkdir()
            (pkg / "__init__.py").write_text('__all__ = ["legacy_api"]\n', encoding="utf-8")
            (repo / "README.md").write_text("# app\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, capture_output=True, check=True)
            subprocess.run(["git", "commit", "-m", "v0.1.0"], cwd=repo, capture_output=True, check=True)
            subprocess.run(["git", "tag", "v0.1.0"], cwd=repo, capture_output=True, check=True)

            # Audit with no new drift -> PASS even though legacy_api is undocumented
            pass_proc = _run(["audit", "--format", "json", "--quiet"], cwd=repo)
            self.assertEqual(pass_proc.returncode, 0)
            data = json.loads(pass_proc.stdout)
            self.assertEqual(data["kind"], "audit")
            self.assertEqual(data["gate"], "PASS")
            self.assertEqual(data["excluded_pre_existing"], 1)

            # Add new export -> audit FAILs on new_api only
            (pkg / "__init__.py").write_text('__all__ = ["legacy_api", "new_api"]\n', encoding="utf-8")
            fail_proc = _run(["audit", "--format", "json", "--quiet"], cwd=repo)
            self.assertEqual(fail_proc.returncode, 1)
            fail_data = json.loads(fail_proc.stdout)
            self.assertEqual([i["token"] for i in fail_data["drift"]["missing_from_docs"]], ["new_api"])
            self.assertTrue(fail_data["drift"]["missing_from_docs"][0]["fingerprint"])
            self.assertTrue(fail_data["next_steps"])

    def test_save_baseline_init_agent_install_and_json_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "src" / "pkg").mkdir(parents=True)
            (repo / "docs").mkdir()
            (repo / ".cursor").mkdir()
            (repo / "src" / "pkg" / "__init__.py").write_text('__all__ = ["old_sym"]\n', encoding="utf-8")
            (repo / "README.md").write_text("# pkg\n", encoding="utf-8")

            init_proc = _run(["init", "--repo", str(repo)])
            self.assertEqual(init_proc.returncode, 0)
            self.assertTrue((repo / ".docs-drift.json").is_file())

            baseline_file = repo / "baseline.json"
            save_proc = _run(["check", "--repo", str(repo), "--save-baseline", str(baseline_file)])
            self.assertEqual(save_proc.returncode, 0)
            self.assertTrue(baseline_file.is_file())

            gate_proc = _run(["check", "--repo", str(repo), "--baseline", str(baseline_file)])
            self.assertEqual(gate_proc.returncode, 0)

            agent_proc = _run(["agent", "install", "--repo", str(repo)])
            self.assertEqual(agent_proc.returncode, 0)
            self.assertTrue((repo / ".cursor" / "skills" / "docs-drift-gate" / "SKILL.md").is_file())

            err_proc = _run(["check", "--repo", str(repo / "does-not-exist"), "--format", "json"])
            self.assertEqual(err_proc.returncode, 2)
            err_json = json.loads(err_proc.stdout)
            self.assertTrue(err_json["error"])
            self.assertEqual(err_json["exit_code"], 2)

    def test_cp1252_stdout_encoding_does_not_crash(self) -> None:
        env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
        proc = _run(["--repo", str(FIXTURE)], env=env, encoding="cp1252")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Missing from docs", proc.stdout)
        self.assertIn("X FAIL", proc.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            pkg = repo / "pkg"
            pkg.mkdir()
            (pkg / "__init__.py").write_text(
                '__all__ = ["deploy"]\n\ndef deploy():\n    """Deploy \U0001f680 \u2014 fast."""\n    pass\n',
                encoding="utf-8",
            )
            (repo / "README.md").write_text("# pkg\n", encoding="utf-8")

            p1 = _run(["--repo", str(repo)], env=env, encoding="cp1252")
            self.assertEqual(p1.returncode, 1)
            self.assertIn("X FAIL", p1.stdout)

            p2 = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "collect_drift.py"), "--repo", str(repo), "--format", "md"],
                env=env,
                capture_output=True,
                text=True,
                encoding="cp1252",
                errors="replace",
                check=False,
            )
            self.assertEqual(p2.returncode, 0)

            p3 = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "verify_patch.py"), "--repo", str(repo), "--format", "md"],
                env=env,
                capture_output=True,
                text=True,
                encoding="cp1252",
                errors="replace",
                check=False,
            )
            self.assertEqual(p3.returncode, 1)


if __name__ == "__main__":
    unittest.main()
