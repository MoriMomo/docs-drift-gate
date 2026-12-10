import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
FIXTURE = ROOT / "tests" / "fixtures" / "sample_pkg"


class TestDocsDriftGate(unittest.TestCase):
    def test_detects_all_four_drift_categories(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "collect_drift.py"),
                "--repo",
                str(FIXTURE),
                "--format",
                "json",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["summary"]["status"], "DRIFT_DETECTED")
        self.assertEqual(
            [i["token"] for i in data["drift"]["missing_from_docs"]], ["export_report"]
        )
        self.assertEqual(
            [i["token"] for i in data["drift"]["stale_in_docs"]], ["old_helper"]
        )
        self.assertEqual(
            [i["token"] for i in data["drift"]["cli_flag_missing"]], ["--strict"]
        )
        self.assertEqual(
            [i["token"] for i in data["drift"]["cli_flag_stale"]], ["--legacy-mode"]
        )

    def test_verify_patch_passes_after_fixing_docs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo_copy = Path(tmp) / "sample_pkg"
            shutil.copytree(FIXTURE, repo_copy)

            fail_proc = subprocess.run(
                [sys.executable, str(SCRIPTS / "verify_patch.py"), "--repo", str(repo_copy)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(fail_proc.returncode, 1)
            self.assertEqual(json.loads(fail_proc.stdout)["gate"], "FAIL")

            (repo_copy / "README.md").write_text(
                "# acme_cli\n\n"
                "<!-- docs-drift-ignore: --legacy-mode -->\n"
                "Use `parse_config` and `export_report`.\n\n"
                "```bash\nacme --output report.json --strict\n```\n",
                encoding="utf-8",
            )

            pass_proc = subprocess.run(
                [sys.executable, str(SCRIPTS / "verify_patch.py"), "--repo", str(repo_copy)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(pass_proc.returncode, 0)
            self.assertEqual(json.loads(pass_proc.stdout)["gate"], "PASS")


if __name__ == "__main__":
    unittest.main()
