import json
import os
import re
import subprocess
import sys
import unittest

from tests.helpers import ROOT, SRC, run_cli
from fetchdepth_check import __version__
from fetchdepth_check.rules import RULES


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _sections(text: str) -> dict:
    """Split a simple TOML document into {section: body} without tomllib (Python 3.10 compatible)."""
    out: dict = {}
    current = ""
    buf: list = []
    for line in text.splitlines():
        m = re.match(r"^\s*\[([^\]]+)\]\s*$", line)
        if m:
            out[current] = "\n".join(buf)
            current = m.group(1)
            buf = []
        else:
            buf.append(line)
    out[current] = "\n".join(buf)
    return out


def _value(body: str, key: str) -> str:
    m = re.search(rf"^{re.escape(key)}\s*=\s*(.+?)\s*$", body, re.M)
    if m is None:
        raise AssertionError(f"key {key!r} not found")
    return m.group(1).strip()


class TestPackaging(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sections = _sections(read("pyproject.toml"))
        cls.project = cls.sections["project"]

    def test_name_and_version(self):
        self.assertEqual(_value(self.project, "name"), '"fetchdepth-check"')
        self.assertEqual(_value(self.project, "version"), f'"{__version__}"')

    def test_zero_runtime_dependencies(self):
        self.assertEqual(_value(self.project, "dependencies"), "[]")

    def test_python_requirement(self):
        self.assertEqual(_value(self.project, "requires-python"), '">=3.10"')

    def test_console_script(self):
        scripts = self.sections["project.scripts"]
        self.assertEqual(_value(scripts, "fetchdepth-check"), '"fetchdepth_check.cli:main"')

    def test_license_is_mit(self):
        self.assertEqual(_value(self.project, "license"), '{ text = "MIT" }')
        text = read("LICENSE")
        self.assertTrue(text.startswith("MIT License"))
        self.assertIn("Permission is hereby granted, free of charge", text)
        self.assertIn("THE SOFTWARE IS PROVIDED \"AS IS\"", text)
        self.assertIn("2026", text)

    def test_build_backend_is_setuptools(self):
        self.assertEqual(_value(self.sections["build-system"], "build-backend"), '"setuptools.build_meta"')

    def test_package_discovery(self):
        where = _value(self.sections["tool.setuptools.packages.find"], "where")
        self.assertEqual(where, '["src"]')

    def test_project_urls_points_at_the_repository(self):
        self.assertIn("github.com/LILILI2007/fetchdepth-check", self.sections["project.urls"])

    def test_gitignore_patterns_are_anchored(self):
        lines = [ln.strip() for ln in read(".gitignore").splitlines() if ln.strip() and not ln.startswith("#")]
        for pattern in ("/build/", "/dist/", "*.egg-info/"):
            self.assertIn(pattern, lines)
        # Anchored patterns keep fixture files such as build.yml / lib/ tracked.
        for pattern in lines:
            self.assertFalse(pattern.startswith("**/"), pattern)
        self.assertIn("__pycache__/", lines)
        self.assertIn(".venv/", lines)


class TestReadme(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = read("README.md")

    def test_sections_present(self):
        for heading in (
            "## Why this exists",
            "## What it checks",
            "## Rules",
            "## Install",
            "## Usage",
            "## Examples",
            "## How it is verified",
            "## Limitations",
            "## License",
        ):
            self.assertIn(heading, self.text)

    def test_every_rule_is_documented_with_its_default(self):
        for rule in RULES:
            row = re.search(rf"^\| `{rule.code}` \| (\w+) \|", self.text, re.M)
            self.assertIsNotNone(row, f"{rule.code} missing from the rules table")
            self.assertEqual(row.group(1), rule.default)
            self.assertIn(rule.summary, self.text)

    def test_install_and_usage_cover_every_option(self):
        for token in ("pip install .", "PYTHONPATH=src python -m fetchdepth_check", "fetchdepth-check --version"):
            self.assertIn(token, self.text)
        for flag in ("--format", "--fail-on", "--strict", "--no-vcs-detect", "--list-rules", "--explain", "--version"):
            self.assertIn(flag, self.text)

    def test_exit_codes_are_documented(self):
        self.assertRegex(self.text, r"\*\*Exit codes:\*\* `0`.*`1`.*`2`")

    def test_pain_point_links_are_github_urls(self):
        links = re.findall(r"\]\((https://github\.com/[^)]+)\)", self.text)
        self.assertGreaterEqual(len(links), 10)
        for link in links:
            self.assertRegex(link, r"^https://github\.com/[\w.-]+/[\w.-]+(/(issues|pull)/\d+|#readme)?$")

    def test_examples_mentioned_exist(self):
        for rel in ("examples/clean", "examples/broken"):
            self.assertIn(rel, self.text)
            self.assertTrue((ROOT / rel).is_dir())

    def test_referenced_project_paths_exist(self):
        for rel in (
            "src/fetchdepth_check/yaml_lite.py",
            "src/fetchdepth_check/commands.py",
            "src/fetchdepth_check/engine.py",
            "tests/fixtures",
            "tools/crosscheck_git.py",
            "LICENSE",
        ):
            self.assertTrue((ROOT / rel).exists(), rel)

    def test_ci_snippet_uses_pinned_action_majors(self):
        self.assertIn("actions/checkout@v5", self.text)
        self.assertIn("actions/setup-python@v6", self.text)


class TestCrosscheckTool(unittest.TestCase):
    def test_script_exists_and_has_no_third_party_imports(self):
        text = read("tools/crosscheck_git.py")
        self.assertIn("def main", text)
        for mod in ("import requests", "import yaml", "import git\n"):
            self.assertNotIn(mod, text)

    def test_script_is_valid_python(self):
        import ast

        ast.parse(read("tools/crosscheck_git.py"))


class TestDogfood(unittest.TestCase):
    def test_own_workflows_are_clean(self):
        # The repository's own CI workflow is audited by the tool itself.
        code, out, err = run_cli(ROOT, "--strict")
        self.assertEqual(code, 0, out + err)
        self.assertIn("result: PASS (fail-on: warning)", out)
        self.assertIn("0 errors, 0 warnings, 0 info", out)

    def test_own_ci_workflow_exists_and_runs_the_suite(self):
        ci = ROOT / ".github" / "workflows" / "ci.yml"
        self.assertTrue(ci.is_file())
        code, out, _ = run_cli(ROOT, "--format", "json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        paths = [w["path"] for w in data["workflows"]]
        self.assertIn(".github/workflows/ci.yml", paths)
        text = ci.read_text(encoding="utf-8")
        self.assertIn("unittest discover", text)
        self.assertIn("tools/crosscheck_git.py", text)
        self.assertIn("examples/broken", text)
        self.assertIn("examples/clean", text)
        self.assertIn("fetchdepth-check", text)
        self.assertNotIn("git describe", text)


class TestModuleEntryPoint(unittest.TestCase):
    def test_python_m_fetchdepth_check(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
        proc = subprocess.run(
            [sys.executable, "-m", "fetchdepth_check", "--version"],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), f"fetchdepth-check {__version__}")

    def test_python_m_fetchdepth_check_exit_code_propagates(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
        proc = subprocess.run(
            [sys.executable, "-m", "fetchdepth_check", str(ROOT / "examples" / "broken")],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("result: FAIL", proc.stdout)


if __name__ == "__main__":
    unittest.main()
