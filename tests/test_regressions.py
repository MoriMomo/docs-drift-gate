"""Regression tests: accurate docs must pass, real drift must be reported."""

import json
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "docs_drift.py"
FENCE = "```"

PKG = '__all__ = ["run"]\n\ndef run(x, limit=1):\n    """Run it."""\n'
DOC = "# acme\nUse `run`.\n"
ARGPARSE = "import argparse\np = argparse.ArgumentParser()\n"


def write(root: Path, files: dict[str, str]) -> None:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def cli(root: Path, *args: str) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, str(CLI), *(args or ("check",)), "--format", "json", "--quiet"],
        cwd=root, capture_output=True, text=True, encoding="utf-8", check=False,
    )
    return proc.returncode, json.loads(proc.stdout)


def tokens(verdict: dict) -> set[tuple[str, str]]:
    return {(i["rule_id"], i["token"]) for items in verdict["drift"].values() for i in items}


def git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", "-c", "commit.gpgsign=false", *args],
        cwd=root, capture_output=True, check=True,
    )


class TempRepoCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)

    def fresh(self, files: dict[str, str]) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        write(Path(tmp.name), files)
        return Path(tmp.name)


class TestAccurateDocsPass(TempRepoCase):
    """Each sample is correct documentation, so there must be no findings at all."""

    def assert_clean(self, files: dict[str, str]) -> None:
        code, verdict = cli(self.fresh(files))
        self.assertEqual((tokens(verdict), verdict["doc_validation_errors"], code), (set(), [], 0))

    def test_ways_to_document_an_export(self) -> None:
        samples = {
            "backticks": DOC,
            "double backticks": "Use ``run``.\n",
            "call in backticks": "Use `run()`.\n",
            "the tool's own hint": "Document `run(x, limit = 1)` — Run it.\n",
            "qualified": "Use `acme.run(1)`.\n",
            "heading": "### run\nDoes it.\n",
            "heading signature": "### acme.run(x, limit=1)\nDoes it.\n",
            "html code": "<code>run</code> does it.\n",
            "import then call": f"{FENCE}python\nfrom acme import run\nrun(1)\n{FENCE}\n",
            "parenthesised import": f"{FENCE}python\nfrom acme import (\n    run,  # go\n)\n{FENCE}\n",
            "aliased import": f"{FENCE}python\nfrom acme import run as r\nr(1)\n{FENCE}\n",
            "attribute call": f"{FENCE}python\nimport acme\nacme.run(1)\n{FENCE}\n",
        }
        for name, readme in samples.items():
            with self.subTest(name):
                self.assert_clean({"acme/__init__.py": PKG, "README.md": readme})

    def test_references_to_things_that_exist(self) -> None:
        samples = {
            "constant": (PKG + 'VERSION = "1"\n', "`acme.VERSION`"),
            "annotated constant": (PKG + 'VERSION: str = "1"\n', "`acme.VERSION`"),
            "re-export": (PKG + "from json import loads\n", "`acme.loads`"),
            "conditional def": (PKG + "try:\n    import x\nexcept ImportError:\n    def fallback(): ...\n", "`acme.fallback`"),
            "submodule": (PKG, "`acme.utils`"),
            "module __getattr__": (PKG + "def __getattr__(name): ...\n", "`acme.lazy_thing`"),
            "third-party star import": (PKG + "from json import *\n", "`acme.dumps`"),
        }
        for name, (source, ref) in samples.items():
            with self.subTest(name):
                self.assert_clean(
                    {"acme/__init__.py": source, "acme/utils.py": "X = 1\n", "README.md": f"{DOC}See {ref}.\n"}
                )

    def test_names_that_only_look_like_symbols(self) -> None:
        self.assert_clean({"main.py": "x = 1\n", "config.py": "y = 1\n", "README.md": "Edit `main.py` and `config.json`.\n"})
        # `app` is the Flask object inside app.py, not the module.
        self.assert_clean({"app.py": "import flask\napp = flask.Flask('x')\n", "README.md": "Call `app.run`.\n"})

    def test_code_fences(self) -> None:
        samples = {
            "title attribute": f'{FENCE}python title="a.py"\nx = 1\n{FENCE}\n',
            "brace attributes": f"{FENCE}{{.python linenos=1}}\nx = 1\n{FENCE}\n",
            "doctest": f"{FENCE}python\n>>> for i in [1]:\n...     print(i)\n1\n{FENCE}\n",
            "ipython magics": f"{FENCE}python\n!pip install acme\n%timeit 1\nx = 1\n{FENCE}\n",
            "indented in a list": f"1. Do\n   {FENCE}python\n   x = 1\n   {FENCE}\n",
            "inside a blockquote": f"> {FENCE}python\n> x = 1\n> {FENCE}\n",
            "tildes": "~~~python\nx = 1\n~~~\n",
            "nested longer fence": f"````md\n{FENCE}python\nx = 1\n{FENCE}\n````\n",
        }
        for name, block in samples.items():
            with self.subTest(name):
                self.assert_clean({"acme/__init__.py": PKG, "README.md": DOC + block})

    def test_links(self) -> None:
        links = [
            "[a](/README.md)", "[a](my%20page.md)", "[a](<my page.md>)", "[a](my%20page.md#top)",
            "[a](../../issues)", "[a](vscode:extension/x)", "`[a](nope.md)`",
        ]
        for link in links:
            with self.subTest(link):
                self.assert_clean(
                    {"acme/__init__.py": PKG, "README.md": DOC, "docs/my page.md": "x\n", "docs/a.md": link + "\n"}
                )

    def test_flags(self) -> None:
        samples = {
            "underscore": ("p.add_argument('--dry_run')\n", "`--dry_run`"),
            "either alias": ("p.add_argument('--out', '--output')\n", "`--output`"),
            "boolean optional": ("p.add_argument('--color', action=argparse.BooleanOptionalAction)\n", "`--color`, `--no-color`"),
            "bracket notation": ("p.add_argument('--color', action=argparse.BooleanOptionalAction)\n", "`--[no-]color`"),
            "hidden": ("p.add_argument('--secret', help=argparse.SUPPRESS)\n", "nothing"),
            "another tool's flag": ("p.add_argument('--strict')\n", "`--strict`; test with `pytest --cov`"),
        }
        for name, (source, readme) in samples.items():
            with self.subTest(name):
                self.assert_clean({"c.py": ARGPARSE + source, "README.md": readme + "\n"})

    def test_click_on_off_flag_and_standalone_command(self) -> None:
        source = "import click\n@click.command()\n@click.option('--shout/--no-shout')\ndef main(shout): ...\n"
        self.assert_clean({"c.py": source, "README.md": "Pass `--shout` or `--no-shout`.\n"})

    def test_package_json_exports(self) -> None:
        pkg = json.dumps({
            "name": "@x/kit",
            "bin": {"kit": "cli.js"},
            "exports": {".": "./i.js", "./utils/date": "./d.js", "./icons/*": "./icons/*.js", "./package.json": "./package.json"},
        })
        shell = f"{FENCE}bash\nnpx kit\n{FENCE}\n"
        self.assert_clean({"package.json": pkg, "README.md": shell + "Import `utils/date`.\n"})
        self.assert_clean({"package.json": pkg, "README.md": shell + f"{FENCE}js\nimport d from '@x/kit/utils/date'\n{FENCE}\n"})

    def test_kwargs_of_a_different_function_with_the_same_name(self) -> None:
        block = f"{FENCE}python\nfrom subprocess import run\nrun(['ls'], check=True)\n{FENCE}\n"
        self.assert_clean({"acme/__init__.py": PKG, "README.md": DOC + block})


class TestRealDriftIsReported(TempRepoCase):
    def assert_finds(self, files: dict[str, str], *expected: tuple[str, str]) -> None:
        code, verdict = cli(self.fresh(files))
        self.assertEqual(tokens(verdict), set(expected))
        self.assertEqual(code, 1)

    def test_dunder_all_mutations(self) -> None:
        for change in ('__all__ += ["extra"]', '__all__.append("extra")', '__all__.extend(["extra"])', '__all__ = ["run"] + ["extra"]'):
            with self.subTest(change):
                self.assert_finds(
                    {"acme/__init__.py": f"{PKG}def extra(): ...\n{change}\n", "README.md": DOC}, ("DDG-001", "extra")
                )

    def test_typer_options_without_explicit_names(self) -> None:
        source = (
            "import typer\nfrom typing import Annotated\napp = typer.Typer()\n"
            "@app.command()\n"
            "def go(name: str, dry_run: bool = typer.Option(False), tag: Annotated[str, typer.Option()] = '', size: int = 3): ...\n"
        )
        self.assert_finds(
            {"c.py": source, "README.md": "Run `go`.\n"},
            ("DDG-003", "--dry-run"), ("DDG-003", "--tag"), ("DDG-003", "--size"),
        )

    def test_removed_symbol_import_flag_and_kwarg(self) -> None:
        block = f"{FENCE}python\nfrom acme import run, gone\nrun(1, nope=2)\n{FENCE}\n"
        self.assert_finds(
            {"acme/__init__.py": PKG, "README.md": block + "Also `acme.vanished()`.\n"},
            ("DDG-002", "gone"), ("DDG-002", "vanished"), ("DDG-007", "run(nope=...)"),
        )

    def test_stale_findings_have_line_numbers(self) -> None:
        _, verdict = cli(self.fresh({"acme/__init__.py": PKG, "README.md": DOC + "\nAlso `acme.gone`.\n"}))
        self.assertEqual(verdict["drift"]["stale_in_docs"][0]["line"], 4)

    def test_broken_link_and_bad_python_still_fail(self) -> None:
        block = f"{FENCE}python\ndef broken(:\n{FENCE}\n"
        code, verdict = cli(self.fresh({"acme/__init__.py": PKG, "README.md": DOC + "[a](/nope.md)\n" + block}))
        self.assertEqual({e["kind"] for e in verdict["doc_validation_errors"]}, {"broken_link", "invalid_python_fence"})
        self.assertEqual(code, 1)

    def test_link_with_an_impossible_path_is_reported_not_a_crash(self) -> None:
        code, verdict = cli(self.fresh({"acme/__init__.py": PKG, "README.md": DOC + "[a](x%00y)\n"}))
        self.assertEqual((code, [e["kind"] for e in verdict["doc_validation_errors"]]), (1, ["broken_link"]))

    def test_unscannable_files_and_empty_scans_are_not_silent(self) -> None:
        _, verdict = cli(self.fresh({"acme/__init__.py": PKG, "acme/bad.py": "def broken(:\n", "README.md": DOC}))
        self.assertTrue(any("acme/bad.py" in n for n in verdict["notes"]), verdict["notes"])
        _, verdict = cli(self.fresh({"main.go": "package main\n"}))
        self.assertTrue(any("Nothing to check" in n for n in verdict["notes"]), verdict["notes"])

    def test_source_with_bom_is_scanned(self) -> None:
        self.assert_finds({"acme/__init__.py": "﻿" + PKG, "README.md": "x\n"}, ("DDG-001", "run"))


class TestPatternsFromRealProjects(TempRepoCase):
    """False alarms first seen in httpx, pipx, mkdocs and black."""

    def findings(self, files: dict[str, str]) -> tuple[set, list]:
        _, verdict = cli(self.fresh(files))
        return tokens(verdict), [e["kind"] for e in verdict["doc_validation_errors"]]

    def assert_clean(self, files: dict[str, str]) -> None:
        self.assertEqual(self.findings(files), (set(), []))

    def test_internal_modules_are_not_the_public_api(self) -> None:
        internal = '__all__ = ["Helper"]\nclass Helper: ...\n'
        self.assert_clean(
            {"acme/__init__.py": PKG, "acme/core.py": internal, "acme/_impl/__init__.py": internal, "README.md": DOC}
        )
        # A module outside any package is public.
        self.assertEqual(self.findings({"tool.py": internal, "README.md": "x\n"})[0], {("DDG-001", "Helper")})

    def test_reexported_modules_are_public(self) -> None:
        core = '__all__ = ["Helper"]\nclass Helper: ...\n'
        for init in (
            "from .core import *\n",
            "from acme.core import *\n",
            "from . import core\n__all__ = [*core.__all__]\n",
            "from . import core\n__all__ = []\n__all__ += core.__all__\n",
        ):
            with self.subTest(init):
                found, _ = self.findings({"acme/__init__.py": init, "acme/core.py": core, "README.md": "x\n"})
                self.assertEqual(found, {("DDG-001", "Helper")})

    def test_helper_scripts_are_not_the_product(self) -> None:
        script = ARGPARSE + "p.add_argument('--bump')\np.add_subparsers().add_parser('tag')\n"
        files = {"acme/__init__.py": PKG, "acme/cli.py": ARGPARSE + "p.add_argument('--strict')\n"}
        for helper in ("scripts/release.py", "examples/demo.py", "docs_src/demo.py", "tests/conftest.py", "noxfile.py"):
            with self.subTest(helper):
                self.assert_clean({**files, helper: script, "README.md": DOC + "`--strict`. Contributors: use `--bump`.\n"})
        # Without a package, scripts/ is the product.
        self.assertIn(("DDG-003", "--bump"), self.findings({"scripts/release.py": script, "README.md": "x\n"})[0])

    def test_distinctive_names_count_in_plain_text(self) -> None:
        source = '__all__ = ["ReadError", "max_size", "get"]\nclass ReadError(Exception): ...\nmax_size = 1\ndef get(): ...\n'
        found, _ = self.findings({"acme/__init__.py": source, "README.md": "* ReadError\n* max_size\n* get it now\n"})
        self.assertEqual(found, {("DDG-001", "get")})

    def test_generated_reference_docs(self) -> None:
        flags = {"acme/cli.py": ARGPARSE + "p.add_argument('--strict')\n"}
        for name, page in {
            "mkdocstrings symbol": "::: acme.run\n",
            "mkdocstrings module": "::: acme\n",
            "myst automodule": f"{FENCE}{{automodule}} acme\n{FENCE}\n",
            "sphinx automodule": f"{FENCE}{{eval-rst}}\n.. automodule:: acme\n{FENCE}\n",
        }.items():
            with self.subTest(name):
                self.assert_clean({"acme/__init__.py": PKG, "README.md": "x\n", "docs/api.md": page})
        for name, page in {
            "mkdocs-click": "::: mkdocs-click\n    :module: acme.cli\n",
            "program-output": f"{FENCE}{{program-output}} acme --help\n{FENCE}\n",
        }.items():
            with self.subTest(name):
                self.assert_clean({"acme/__init__.py": PKG, **flags, "README.md": DOC, "docs/cli.md": page})

    def test_names_in_rst_docs_count_as_documented(self) -> None:
        files = {"acme/__init__.py": PKG, "acme/cli.py": ARGPARSE + "p.add_argument('--strict')\n"}
        self.assert_clean({**files, "README.md": "x\n", "docs/index.rst": "Call run with --strict.\n"})
        self.assert_clean({**files, "README.rst": "Call run with --strict.\n"})

    def test_changelogs_may_mention_removed_things(self) -> None:
        old = f"Removed `acme.gone` and `--old`.\n{FENCE}python\nrun(x=1, gone=2)\nf(a: int)\n{FENCE}\n"
        files = {"acme/__init__.py": PKG, "acme/cli.py": ARGPARSE + "p.add_argument('--strict')\n", "README.md": DOC + "`--strict`\n"}
        self.assert_clean({**files, "docs/release-notes.md": old})
        self.assertEqual(len(self.findings({**files, "docs/guide.md": old})[0]), 2)

    def test_subpackage_names_are_not_import_names(self) -> None:
        self.assert_clean(
            {"acme/__init__.py": PKG, "acme/config/__init__.py": "", "README.md": DOC + "Read `config.extra_css`.\n"}
        )

    def test_unknown_commands_are_other_tools(self) -> None:
        files = {
            "pyproject.toml": '[project.scripts]\nacme = "acme.cli:main"\n',
            "acme/__init__.py": PKG, "acme/cli.py": ARGPARSE + "p.add_argument('--strict')\n",
        }
        shell = f"{FENCE}console\n(.venv)$ tox -e py -- --full-tree\n$ docker run --rm me/acme acme --strict\n$ pybabel init --input-file x\n{FENCE}\n"
        self.assert_clean({**files, "README.md": DOC + shell + "Run `mitmproxy --certs x`.\n"})
        found, _ = self.findings({**files, "README.md": DOC + f"{FENCE}bash\nuvx acme --strict --old\npython acme/cli.py --older\n{FENCE}\n"})
        self.assertEqual(found, {("DDG-004", "--old"), ("DDG-004", "--older")})

    def test_terminal_output_is_not_a_command(self) -> None:
        files = {"acme/__init__.py": PKG, "acme/cli.py": ARGPARSE + "p.add_subparsers().add_parser('go')\n"}
        prefix = "Run `acme go`.\n"
        pyproject = {"pyproject.toml": '[project.scripts]\nacme = "acme.cli:main"\n'}
        listing = f"{FENCE}console\n$ ls\nacme  tests  README.md\n{FENCE}\n"
        self.assert_clean({**files, **pyproject, "README.md": DOC + prefix + listing})
        typed = f"{FENCE}console\n$ acme gone\n{FENCE}\n"
        found, _ = self.findings({**files, **pyproject, "README.md": DOC + prefix + typed})
        self.assertEqual(found, {("DDG-006", "gone")})

    def test_links_only_a_docs_site_can_resolve(self) -> None:
        page = {"acme/__init__.py": PKG, "README.md": DOC, "docs/a.md": "[a](labels/policy) [b](../guide#x) [c](api.html)\n"}
        self.assertEqual(self.findings(page)[1], ["broken_link"] * 3)
        self.assert_clean({**page, "mkdocs.yml": "site_name: x\n"})
        missing = {**page, "mkdocs.yml": "x\n", "docs/a.md": "[a](gone.md)\n"}
        self.assertEqual(self.findings(missing)[1], ["broken_link"])

    def test_abbreviated_python_examples(self) -> None:
        for name, body in {
            "elided list": "from third_party import (lib1, lib2, ...)\n",
            "comment body": "def f():\n    if x:\n        # do something here...\n",
            "comment body, then more code": "def f(\n    a,\n):\n    # Some code here\n\nx = f(1)\n",
            "cell magic": "%%writefile x.py\nnot python at all\n",
            "multi-line magic": "%timeit f(1, \\\n        2)\nx = 1\n",
        }.items():
            with self.subTest(name):
                self.assert_clean({"acme/__init__.py": PKG, "README.md": f"{DOC}{FENCE}python\n{body}{FENCE}\n"})
        missing_comma = "acme.run({\n    'a': 1()\n    'b': 2\n})\n"
        self.assertEqual(
            self.findings({"acme/__init__.py": PKG, "README.md": f"{DOC}{FENCE}python\n{missing_comma}{FENCE}\n"})[1],
            ["invalid_python_fence"],
        )


class TestAudit(TempRepoCase):
    def commit(self, files: dict[str, str], message: str = "c") -> None:
        write(self.repo, files)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", message)

    def start(self, files: dict[str, str]) -> None:
        git(self.repo, "init", "-q", "-b", "main")
        self.commit(files)

    def test_on_main_compares_with_latest_tag(self) -> None:
        self.start({"acme/__init__.py": PKG, "README.md": DOC})
        git(self.repo, "tag", "v1.0.0")
        self.commit({"acme/__init__.py": PKG + '__all__ += ["fresh"]\ndef fresh(): ...\n'})
        code, verdict = cli(self.repo, "audit")
        self.assertEqual((code, tokens(verdict)), (1, {("DDG-001", "fresh")}))
        # The check usually runs again right after tagging, when HEAD is the tag.
        git(self.repo, "tag", "v1.1.0")
        code, verdict = cli(self.repo, "audit")
        self.assertEqual((code, verdict["base_ref"]), (1, "v1.0.0"))

    def test_on_main_without_tags_scans_everything(self) -> None:
        self.start({"acme/__init__.py": PKG, "README.md": "x\n"})
        code, verdict = cli(self.repo, "audit")
        self.assertEqual((code, tokens(verdict)), (1, {("DDG-001", "run")}))
        self.assertTrue(any("full scan" in n for n in verdict["notes"]))

    def test_branch_is_not_blamed_for_old_problems(self) -> None:
        self.start({"acme/__init__.py": PKG, "README.md": "`acme.gone`\n[old](gone.md)\n"})
        git(self.repo, "checkout", "-qb", "feature")
        self.commit({"README.md": "Intro.\n\n`acme.gone`\n[old](gone.md)\n"})
        code, verdict = cli(self.repo, "audit")
        self.assertEqual((code, tokens(verdict), verdict["doc_validation_errors"]), (0, set(), []))
        self.assertEqual(verdict["excluded_pre_existing"], 3)

    def test_removed_flags_and_commands_fail_even_when_cli_help_is_generated(self) -> None:
        cli_source = ARGPARSE + "p.add_argument('--strict')\ns = p.add_subparsers()\ns.add_parser('go')\ns.add_parser('stop')\n"
        docs = DOC + "Run `acme go --strict`.\n"
        self.start({
            "pyproject.toml": '[project.scripts]\nacme = "acme.cli:main"\n', "acme/__init__.py": PKG,
            "acme/cli.py": cli_source, "README.md": docs, "docs/cli.md": "::: mkdocs-click\n    :module: acme.cli\n",
        })
        for old, new, token in (("--strict", "--pedantic", ("DDG-004", "--strict")), ("'go'", "'run'", ("DDG-006", "go"))):
            with self.subTest(old):
                git(self.repo, "checkout", "-q", "-B", "feature", "main")
                self.commit({"acme/cli.py": cli_source.replace(old, new)})
                code, verdict = cli(self.repo, "audit")
                self.assertEqual((code, tokens(verdict)), (1, {token}))
        # A flag the code never had may belong to another tool, so it stays a warning.
        git(self.repo, "checkout", "-q", "-B", "feature", "main")
        self.commit({"README.md": docs + "`--other`\n"})
        code, verdict = cli(self.repo, "audit")
        self.assertEqual((code, tokens(verdict)), (0, {("DDG-004", "--other")}))

    def test_branch_is_blamed_for_new_doc_mistakes(self) -> None:
        self.start({"acme/__init__.py": PKG, "README.md": DOC + "[g](docs/g.md)\n", "docs/g.md": "x\n"})
        for name, files in {
            "imaginary function": {"README.md": DOC + "`acme.imaginary`\n"},
            "docs deleted": {"README.md": "x\n"},
            "broken link": {"README.md": DOC + "[n](nope.md)\n"},
        }.items():
            with self.subTest(name):
                git(self.repo, "checkout", "-q", "-B", "feature", "main")
                self.commit(files)
                self.assertEqual(cli(self.repo, "audit")[0], 1)
        git(self.repo, "checkout", "-q", "-B", "feature", "main")
        (self.repo / "docs" / "g.md").unlink()
        git(self.repo, "commit", "-qam", "remove link target")
        self.assertEqual(cli(self.repo, "audit")[0], 1)

    def test_invalid_base_is_a_usage_error(self) -> None:
        self.start({"acme/__init__.py": PKG, "README.md": DOC})
        self.assertEqual(cli(self.repo, "audit", "--base", "nope")[0], 2)


class TestInstalledSkill(TempRepoCase):
    def test_installing_does_not_pollute_the_scan(self) -> None:
        write(self.repo, {"acme/__init__.py": PKG, "README.md": DOC})
        subprocess.run([sys.executable, str(CLI), "agent", "install"], cwd=self.repo, capture_output=True, check=True)
        installed = self.repo / ".claude" / "skills" / "docs-drift-gate"
        self.assertTrue((installed / "SKILL.md").is_file())
        self.assertEqual(list(installed.rglob("__pycache__")), [])
        code, verdict = cli(self.repo)
        self.assertEqual((code, tokens(verdict)), (0, set()))
        # A copy kept in a visible folder must not be scanned either.
        shutil.copytree(installed, self.repo / "skills" / "docs-drift-gate")
        self.assertEqual(tokens(cli(self.repo)[1]), set())

    def test_next_step_is_runnable(self) -> None:
        write(self.repo, {"acme/__init__.py": PKG, "README.md": "x\n"})
        _, verdict = cli(self.repo)
        argv = shlex.split(verdict["next_steps"][0])
        self.assertEqual(Path(argv[1]).resolve(), CLI.resolve())
        proc = subprocess.run([sys.executable, *argv[1:]], cwd=self.repo, capture_output=True, check=False)
        self.assertEqual(proc.returncode, 1)

    def test_skill_md_commands_use_the_skill_folder(self) -> None:
        text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        commands = re.findall(r"^python\S* .*$", text, re.M)
        self.assertTrue(commands)
        for command in commands:
            self.assertIn("<skill-dir>/scripts/docs_drift.py", command)

    def test_baseline_covers_doc_validation_errors(self) -> None:
        write(self.repo, {"acme/__init__.py": PKG, "README.md": DOC + "[old](gone.md)\n"})
        cli(self.repo, "check", "--save-baseline", "b.json")
        self.assertEqual(cli(self.repo, "check", "--baseline", "b.json")[0], 0)
        write(self.repo, {"README.md": DOC + "[old](gone.md)\n[new](gone2.md)\n"})
        self.assertEqual(cli(self.repo, "check", "--baseline", "b.json")[0], 1)

    def test_repo_passes_its_own_gate(self) -> None:
        code, verdict = cli(ROOT)
        self.assertEqual((code, tokens(verdict), verdict["doc_validation_errors"]), (0, set(), []))


if __name__ == "__main__":
    unittest.main()
