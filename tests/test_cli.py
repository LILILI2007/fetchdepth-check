import json
import tempfile
import unittest
from pathlib import Path

from tests.helpers import EXAMPLES, run_cli, write_tree
from fetchdepth_check import __version__
from fetchdepth_check.rules import RULES


class TestExamples(unittest.TestCase):
    def test_clean_example_passes(self):
        code, out, err = run_cli(EXAMPLES / "clean")
        self.assertEqual(code, 0, out + err)
        self.assertIn("result: PASS (fail-on: error)", out)
        self.assertIn("0 errors, 0 warnings, 0 info across 1 workflow (2 jobs, 6 steps)", out)
        self.assertIn("ok  2 jobs, 6 steps checked, no findings", out)
        self.assertIn("setuptools-scm (pyproject.toml: [tool.setuptools_scm])", out)
        self.assertEqual(err, "")

    def test_broken_example_fails(self):
        code, out, err = run_cli(EXAMPLES / "broken")
        self.assertEqual(code, 1, out + err)
        self.assertIn("result: FAIL (fail-on: error)", out)
        self.assertIn("5 errors, 0 warnings, 1 info across 1 workflow (5 jobs, 12 steps)", out)
        self.assertIn("[error] SHALLOW_HISTORY  line 22  job=release  step='Build sdist and wheel'", out)
        self.assertIn("[info] DYNAMIC_FETCH_DEPTH  line 58  job=matrix  step='Count commits'", out)

    def test_clean_example_strict_passes(self):
        code, out, _ = run_cli(EXAMPLES / "clean", "--strict")
        self.assertEqual(code, 0)
        self.assertIn("result: PASS (fail-on: warning)", out)

    def test_broken_example_strict_still_fails(self):
        code, out, _ = run_cli(EXAMPLES / "broken", "--strict")
        self.assertEqual(code, 1)
        self.assertIn("result: FAIL (fail-on: warning)", out)


class TestJsonFormat(unittest.TestCase):
    def test_json_broken_example(self):
        code, out, err = run_cli(EXAMPLES / "broken", "--format", "json")
        self.assertEqual(code, 1)
        self.assertEqual(err, "")
        data = json.loads(out)
        self.assertEqual(data["tool"], "fetchdepth-check")
        self.assertEqual(data["version"], __version__)
        self.assertEqual(data["fail_on"], "error")
        self.assertEqual(data["repo"]["vcs_versioning"][0]["tool"], "setuptools-scm")
        self.assertEqual(data["summary"]["errors"], 5)
        self.assertEqual(data["summary"]["warnings"], 0)
        self.assertEqual(data["summary"]["infos"], 1)
        self.assertEqual(data["summary"]["workflows"], 1)
        self.assertEqual(data["summary"]["jobs"], 5)
        self.assertEqual(data["summary"]["steps"], 12)
        self.assertTrue(data["summary"]["failed"])
        self.assertEqual(data["workflows"][0]["path"], ".github/workflows/release.yml")
        first = data["workflows"][0]["findings"][0]
        for key in ("code", "severity", "workflow", "line", "job", "step", "message", "hint"):
            self.assertIn(key, first)
        self.assertEqual(first["code"], "SHALLOW_HISTORY")
        self.assertEqual(first["line"], 22)
        self.assertEqual(first["job"], "release")
        self.assertEqual(data["notes"], [])

    def test_json_clean_example(self):
        code, out, _ = run_cli(EXAMPLES / "clean", "--format", "json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["summary"]["failed"], False)
        self.assertEqual(data["summary"]["errors"], 0)
        self.assertEqual([w["findings"] for w in data["workflows"]], [[]])

    def test_json_fail_on_never_flips_failed_flag(self):
        code, out, _ = run_cli(EXAMPLES / "broken", "--format", "json", "--fail-on", "never")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["fail_on"], "never")
        self.assertFalse(data["summary"]["failed"])
        self.assertEqual(data["summary"]["errors"], 5)


class TestGithubFormat(unittest.TestCase):
    def test_annotations_for_broken_example(self):
        code, out, _ = run_cli(EXAMPLES / "broken", "--format", "github")
        self.assertEqual(code, 1)
        lines = out.splitlines()
        self.assertEqual(len(lines), 6)
        self.assertEqual(sum(1 for ln in lines if ln.startswith("::error ")), 5)
        self.assertEqual(sum(1 for ln in lines if ln.startswith("::notice ")), 1)
        self.assertTrue(
            lines[0].startswith(
                "::error file=.github/workflows/release.yml,line=22,"
                "title=SHALLOW_HISTORY (job release%3A Build sdist and wheel)::"
            ),
            lines[0],
        )
        self.assertTrue(lines[-1].startswith("::notice file=.github/workflows/release.yml,line=58,"))

    def test_annotations_for_clean_example_are_empty(self):
        code, out, _ = run_cli(EXAMPLES / "clean", "--format", "github")
        self.assertEqual(code, 0)
        self.assertEqual(out, "")

    def test_property_and_data_escaping(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            write_tree(
                base,
                {
                    ".github/workflows/ci.yml": (
                        "on: push\n"
                        "jobs:\n"
                        "  build:\n"
                        "    runs-on: ubuntu-latest\n"
                        "    steps:\n"
                        "      - uses: actions/checkout@v7\n"
                        "      - name: \"Tags, 100%: describe\"\n"
                        "        run: |\n"
                        "          echo one\n"
                        "          git describe --tags\n"
                    )
                },
            )
            code, out, _ = run_cli(base, "--format", "github")
            self.assertEqual(code, 1)
            line = out.splitlines()[0]
            self.assertIn("title=SHALLOW_HISTORY (job build%3A Tags%2C 100%25%3A describe)", line)
            self.assertIn("line=10", line)
            self.assertNotIn("\n", line)


class TestExitCodesAndOptions(unittest.TestCase):
    def test_fail_on_levels(self):
        self.assertEqual(run_cli(EXAMPLES / "broken", "--fail-on", "never")[0], 0)
        self.assertEqual(run_cli(EXAMPLES / "broken", "--fail-on", "info")[0], 1)
        self.assertEqual(run_cli(EXAMPLES / "broken", "--fail-on", "warning")[0], 1)
        self.assertEqual(run_cli(EXAMPLES / "broken", "--fail-on", "error")[0], 1)
        self.assertEqual(run_cli(EXAMPLES / "clean", "--fail-on", "info")[0], 0)

    def test_warning_only_repo_passes_by_default_and_fails_under_strict(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            write_tree(
                base,
                {
                    ".github/workflows/anchors.yml": (
                        "x-common: &common\n"
                        "  runs-on: ubuntu-latest\n"
                        "on: push\n"
                        "jobs:\n"
                        "  a: *common\n"
                    )
                },
            )
            code, out, _ = run_cli(base)
            self.assertEqual(code, 0)
            self.assertIn("[warning] WORKFLOW_PARSE", out)
            self.assertIn("result: PASS (fail-on: error)", out)
            self.assertEqual(run_cli(base, "--strict")[0], 1)
            self.assertEqual(run_cli(base, "--fail-on", "warning")[0], 1)
            self.assertEqual(run_cli(base, "--fail-on", "error")[0], 0)

    def test_no_vcs_detect(self):
        code, out, _ = run_cli(EXAMPLES / "broken", "--format", "json", "--no-vcs-detect")
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(data["repo"]["vcs_versioning"], [])
        self.assertEqual(data["summary"]["errors"], 4)
        messages = [f["message"] for w in data["workflows"] for f in w["findings"]]
        self.assertFalse(any("python -m build" in m for m in messages))
        self.assertTrue(any("git describe --tags" in m for m in messages))

    def test_missing_path_is_exit_two(self):
        code, out, err = run_cli("no/such/directory/anywhere")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("fetchdepth-check: path does not exist: no/such/directory/anywhere", err)

    def test_empty_directory_emits_note_and_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _ = run_cli(tmp)
            self.assertEqual(code, 0)
            self.assertIn("note:", out)
            self.assertIn("no workflow files found", out)
            code, out, _ = run_cli(tmp, "--format", "json")
            self.assertEqual(code, 0)
            data = json.loads(out)
            self.assertEqual(data["workflows"], [])
            self.assertTrue(any("no workflow files found" in n for n in data["notes"]))
            code, out, _ = run_cli(tmp, "--format", "github")
            self.assertEqual(code, 0)
            self.assertTrue(out.startswith("::notice::"))
            self.assertIn("no workflow files found", out)

    def test_empty_directory_with_strict_still_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _ = run_cli(tmp, "--strict")
            self.assertEqual(code, 0)
            self.assertIn("result: PASS", out)

    def test_single_file_target_uses_repo_root_for_vcs_and_paths(self):
        wf = EXAMPLES / "broken" / ".github" / "workflows" / "release.yml"
        code, out, _ = run_cli(wf, "--format", "json")
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(data["repo"]["path"], ".")
        self.assertEqual(data["workflows"][0]["path"], ".github/workflows/release.yml")
        self.assertEqual(data["summary"]["errors"], 5)
        self.assertEqual(data["repo"]["vcs_versioning"][0]["tool"], "setuptools-scm")

    def test_plain_file_outside_repo_is_still_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            wf = Path(tmp) / "wf.yml"
            wf.write_text(
                "on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n"
                "      - uses: actions/checkout@v7\n      - run: git describe --tags\n",
                encoding="utf-8",
                newline="\n",
            )
            code, out, _ = run_cli(wf, "--format", "json")
            self.assertEqual(code, 1)
            data = json.loads(out)
            self.assertEqual(data["workflows"][0]["path"], "wf.yml")
            self.assertEqual(data["workflows"][0]["findings"][0]["line"], 7)

    def test_workflows_directory_target(self):
        wf_dir = EXAMPLES / "broken" / ".github" / "workflows"
        code, out, _ = run_cli(wf_dir, "--format", "json")
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(data["workflows"][0]["path"], "release.yml")

    def test_duplicate_targets_are_deduplicated(self):
        code, out, _ = run_cli(EXAMPLES / "broken", EXAMPLES / "broken", "--format", "json")
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(data["summary"]["workflows"], 1)

    def test_multiple_targets_are_combined(self):
        code, out, _ = run_cli(EXAMPLES / "clean", EXAMPLES / "broken", "--format", "json")
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(data["summary"]["workflows"], 2)
        self.assertEqual(len(data["workflows"]), 2)

    def test_note_and_findings_can_coexist(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _ = run_cli(tmp, EXAMPLES / "broken", "--format", "json")
            self.assertEqual(code, 1)
            data = json.loads(out)
            self.assertEqual(data["summary"]["workflows"], 1)
            self.assertTrue(any("no workflow files found" in n for n in data["notes"]))


class TestRuleIntrospection(unittest.TestCase):
    def test_list_rules_text(self):
        code, out, _ = run_cli("--list-rules")
        self.assertEqual(code, 0)
        self.assertIn(f"{len(RULES)} rules", out.splitlines()[0])
        for rule in RULES:
            self.assertIn(rule.code, out)

    def test_list_rules_json(self):
        code, out, _ = run_cli("--list-rules", "--format", "json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual([d["code"] for d in data], [r.code for r in RULES])
        for d in data:
            self.assertEqual(set(d), {"code", "default", "summary", "hint"})
            self.assertIn(d["default"], ("error", "warning", "info"))

    def test_explain_is_case_insensitive(self):
        code, out, _ = run_cli("--explain", "shallow_history")
        self.assertEqual(code, 0)
        self.assertIn("SHALLOW_HISTORY  (default severity: error)", out)
        self.assertIn("0.1.dev1", out)
        self.assertIn("hint:", out)

    def test_explain_unknown_code_is_exit_two(self):
        code, out, err = run_cli("--explain", "NOPE")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("unknown rule code 'NOPE'", err)

    def test_explain_every_rule(self):
        for rule in RULES:
            code, out, _ = run_cli("--explain", rule.code)
            self.assertEqual(code, 0)
            self.assertIn(rule.code, out)
            self.assertIn(rule.summary, out)


class TestMetaOutput(unittest.TestCase):
    def test_version(self):
        code, out, _ = run_cli("--version")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), f"fetchdepth-check {__version__}")

    def test_version_matches_pyproject(self):
        from tests.helpers import ROOT

        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn(f'version = "{__version__}"', text)

    def test_help_mentions_examples(self):
        code, out, _ = run_cli("--help")
        self.assertEqual(code, 0)
        self.assertIn("fetchdepth-check path/to/repo", out)
        self.assertIn("--format", out)
        self.assertIn("--explain", out)

    def test_unknown_format_is_rejected_by_argparse(self):
        code, _, err = run_cli("--format", "xml")
        self.assertEqual(code, 2)
        self.assertIn("invalid choice", err)

    def test_text_output_ends_with_newline(self):
        _, out, _ = run_cli(EXAMPLES / "clean")
        self.assertTrue(out.endswith("\n"))
        self.assertFalse(out.endswith("\n\n"))


if __name__ == "__main__":
    unittest.main()
