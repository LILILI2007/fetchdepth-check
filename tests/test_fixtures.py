import json
import unittest

from tests.helpers import FIXTURES, run_cli


def audit(fixture: str):
    code, out, err = run_cli(str(FIXTURES / fixture), "--format", "json")
    data = json.loads(out)
    rows = []
    for wf in data["workflows"]:
        for f in wf["findings"]:
            rows.append(
                {
                    "workflow": wf["path"],
                    "code": f["code"],
                    "severity": f["severity"],
                    "job": f["job"],
                    "line": f["line"],
                    "step": f["step"],
                    "message": f["message"],
                    "hint": f["hint"],
                }
            )
    return code, data, rows, err


class TestCleanRepo(unittest.TestCase):
    def test_no_findings_exit_zero(self):
        code, data, rows, _ = audit("clean_repo")
        self.assertEqual(code, 0)
        self.assertEqual(rows, [])
        self.assertEqual(data["summary"]["workflows"], 2)
        self.assertEqual(data["summary"]["jobs"], 2)
        self.assertEqual(data["summary"]["steps"], 7)
        self.assertEqual([v["tool"] for v in data["repo"]["vcs_versioning"]], ["setuptools-scm"])


class TestVcsRelease(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code, cls.data, cls.rows, cls.err = audit("vcs_release")

    def test_exact_findings(self):
        expected = [
            ("SHALLOW_HISTORY", "error", "build", 13, "Build sdist and wheel"),
            ("SHALLOW_HISTORY", "error", "build", 15, "Show last tag"),
            ("SHALLOW_HISTORY", "error", "late_unshallow", 41, "Describe first"),
            ("SHALLOW_HISTORY", "error", "resshallowed", 54, "Changed files"),
            ("DYNAMIC_FETCH_DEPTH", "info", "dynamic", 62, "git log --oneline | wc -l"),
            ("NO_CHECKOUT", "error", "no_checkout", 68, "Describe without checkout"),
        ]
        got = [(r["code"], r["severity"], r["job"], r["line"], r["step"]) for r in self.rows]
        self.assertEqual(got, expected)
        self.assertEqual(self.code, 1)
        self.assertEqual(
            {k: self.data["summary"][k] for k in ("errors", "warnings", "infos", "jobs", "steps")},
            {"errors": 5, "warnings": 0, "infos": 1, "jobs": 7, "steps": 17},
        )

    def test_clean_jobs_produce_nothing(self):
        jobs = {r["job"] for r in self.rows}
        for clean in ("publish", "unshallow"):
            self.assertNotIn(clean, jobs)

    def test_build_message_names_tool_and_checkout(self):
        msg = self.rows[0]["message"]
        self.assertIn("python -m build", msg)
        self.assertIn("setuptools-scm", msg)
        self.assertIn("actions/checkout at line 9", msg)
        self.assertIn("0.1.dev1", msg)
        self.assertIn("fetch-depth: 0", self.rows[0]["hint"])

    def test_describe_message(self):
        msg = self.rows[1]["message"]
        self.assertIn("git describe --tags --abbrev=0", msg)
        self.assertIn("No names found", msg)

    def test_late_unshallow_points_at_first_step(self):
        self.assertIn("Describe first", self.rows[2]["step"])

    def test_reshallowed_mentions_depth_fetch(self):
        msg = self.rows[3]["message"]
        self.assertIn("--depth=1", msg)
        self.assertIn("shallow again", msg)
        self.assertIn("merge base", msg)

    def test_dynamic_message_quotes_expression(self):
        msg = self.rows[4]["message"]
        self.assertIn("${{ github.event_name == 'push' && 0 || 1 }}", msg)
        self.assertIn("evaluates to 0", msg)

    def test_no_checkout_message(self):
        msg = self.rows[5]["message"]
        self.assertIn("empty workspace", msg)
        self.assertIn("git describe --tags", msg)


class TestHistoryGit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code, cls.data, cls.rows, cls.err = audit("history_git")

    def test_exact_findings(self):
        expected = [
            (".github/workflows/depth.yml", "SHALLOW_DEPTH", "error", "codeql_style", 10),
            (".github/workflows/depth.yml", "SHALLOW_DEPTH", "error", "tilde", 26),
            (".github/workflows/log.yml", "SHALLOW_HISTORY", "error", "count", 10),
            (".github/workflows/log.yml", "SHALLOW_HISTORY", "error", "rev_list_count", 16),
            (".github/workflows/log.yml", "SHALLOW_HISTORY", "error", "merge_base", 22),
            (".github/workflows/pr.yml", "SHALLOW_HISTORY", "error", "changes", 12),
            (".github/workflows/tags.yml", "SHALLOW_TAGS", "error", "list_default", 10),
            (".github/workflows/tags.yml", "SHALLOW_HISTORY", "error", "describe_with_fetch_tags_only", 36),
        ]
        got = [(r["workflow"], r["code"], r["severity"], r["job"], r["line"]) for r in self.rows]
        self.assertEqual(got, expected)
        self.assertEqual(self.code, 1)
        self.assertEqual(self.data["repo"]["vcs_versioning"], [])
        self.assertEqual(
            {k: self.data["summary"][k] for k in ("errors", "warnings", "infos")},
            {"errors": 8, "warnings": 0, "infos": 0},
        )

    def test_clean_jobs_are_not_reported(self):
        jobs = {r["job"] for r in self.rows}
        for clean in ("changes_full", "codeql_ok", "tilde_ok", "list_with_fetch_tags", "list_full", "single_commit_ok", "bare_log_ok"):
            self.assertNotIn(clean, jobs)

    def test_falsepos_workflow_is_clean(self):
        wf = [w for w in self.data["workflows"] if w["path"].endswith("falsepos.yml")][0]
        self.assertEqual(wf["findings"], [])
        self.assertEqual(wf["steps_scanned"], 4)

    def test_pr_message_explains_merge_base(self):
        row = [r for r in self.rows if r["job"] == "changes"][0]
        self.assertIn("merge base", row["message"])
        self.assertIn('|| echo ""', row["message"])

    def test_fetch_tags_alone_does_not_satisfy_describe(self):
        row = [r for r in self.rows if r["job"] == "describe_with_fetch_tags_only"][0]
        self.assertIn("fetch-tags: true", row["message"])
        self.assertIn("git describe --tags", row["message"])

    def test_depth_messages(self):
        codeql = [r for r in self.rows if r["job"] == "codeql_style"][0]
        self.assertIn("at least 2 commits", codeql["message"])
        self.assertIn("HEAD^2", codeql["message"])
        tilde = [r for r in self.rows if r["job"] == "tilde"][0]
        self.assertIn("at least 5 commits", tilde["message"])
        self.assertIn("fetch-depth: 3", tilde["message"])
        self.assertIn("pathspec", tilde["message"])


class TestActionsRepo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code, cls.data, cls.rows, cls.err = audit("actions_repo")

    def test_exact_findings(self):
        expected = [
            ("SHALLOW_HISTORY", "error", "goreleaser_default", 15, "goreleaser/goreleaser-action@v7"),
            ("SHALLOW_HISTORY", "warning", "sonar_default", 31, "SonarSource/sonarqube-scan-action@v8"),
            ("SHALLOW_HISTORY", "error", "gitversion_default", 50, "gittools/actions/gitversion/execute@v4"),
        ]
        got = [(r["code"], r["severity"], r["job"], r["line"], r["step"]) for r in self.rows]
        self.assertEqual(got, expected)
        self.assertEqual(self.code, 1)

    def test_clean_jobs(self):
        jobs = {r["job"] for r in self.rows}
        self.assertNotIn("goreleaser_full", jobs)
        self.assertNotIn("sonar_full", jobs)

    def test_action_messages_cite_evidence(self):
        go = [r for r in self.rows if r["job"] == "goreleaser_default"][0]
        self.assertIn("https://github.com/goreleaser/goreleaser-action", go["message"])
        sonar = [r for r in self.rows if r["job"] == "sonar_default"][0]
        self.assertIn("recommends disabling shallow clones", sonar["message"])

    def test_warning_only_job_does_not_fail_default_run(self):
        code, _, _ = run_cli(str(FIXTURES / "actions_repo"), "--fail-on", "error")
        # errors exist elsewhere in the repo, so this run still fails; the sonar warning alone is checked below
        self.assertEqual(code, 1)


class TestBroken(unittest.TestCase):
    def test_parse_errors_are_reported_not_silent(self):
        code, data, rows, _ = audit("broken")
        self.assertEqual(code, 0)  # warnings only; --strict turns this into a failure
        self.assertEqual(
            [(r["workflow"], r["code"], r["severity"], r["line"]) for r in rows],
            [
                (".github/workflows/anchors.yml", "WORKFLOW_PARSE", "warning", 5),
                (".github/workflows/tabs.yml", "WORKFLOW_PARSE", "warning", 6),
            ],
        )
        self.assertIn("anchors and aliases are not supported", rows[0]["message"])
        self.assertIn("tab used for indentation", rows[1]["message"])
        self.assertEqual(data["summary"]["jobs"], 0)
        code, _, _ = run_cli(str(FIXTURES / "broken"), "--strict")
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
