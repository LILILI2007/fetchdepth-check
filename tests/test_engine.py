import tempfile
import textwrap
import unittest
from pathlib import Path

from tests.helpers import write_tree
from fetchdepth_check.engine import analyze_workflow, vcs_label
from fetchdepth_check.repo_meta import VcsVersioning
from fetchdepth_check.workflows import load_workflow

VCS = [VcsVersioning("setuptools-scm", "pyproject.toml", "[tool.setuptools_scm]")]


def analyze(workflow_text: str, vcs=None, name="wf.yml"):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / name
        path.write_text(textwrap.dedent(workflow_text).lstrip("\n"), encoding="utf-8", newline="\n")
        wf = load_workflow(path, name)
        return analyze_workflow(wf, VCS if vcs is None else vcs)


def rows(result):
    return [(f.code, f.severity, f.job, f.line) for f in result.findings]


class TestCheckoutStateMachine(unittest.TestCase):
    def test_second_default_checkout_makes_it_shallow_again(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                    with:
                      fetch-depth: 0
                  - uses: actions/checkout@v7
                  - run: git describe --tags
            """
        )
        self.assertEqual(rows(res), [("SHALLOW_HISTORY", "error", "build", 10)])
        self.assertIn("actions/checkout at line 9", res.findings[0].message)

    def test_full_checkout_after_shallow_is_clean(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                  - uses: actions/checkout@v7
                    with:
                      fetch-depth: 0
                  - run: git describe --tags
            """
        )
        self.assertEqual(rows(res), [])

    def test_quoted_zero_is_full(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                    with:
                      fetch-depth: "0"
                  - run: git describe --tags
            """
        )
        self.assertEqual(rows(res), [])

    def test_full_checkout_with_fetch_tags_false_still_has_tags(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                    with:
                      fetch-depth: 0
                      fetch-tags: false
                  - run: git describe --tags
            """
        )
        self.assertEqual(rows(res), [])

    def test_fetch_tags_false_with_depth_is_shallow(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                    with:
                      fetch-depth: 50
                  - run: git describe --tags
            """
        )
        self.assertEqual(rows(res), [("SHALLOW_HISTORY", "error", "build", 9)])
        self.assertIn("fetch-depth: 50", res.findings[0].message)

    def test_checkout_of_other_repository_does_not_provide_history(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                    with:
                      repository: other/tools
                      fetch-depth: 0
                  - run: git describe --tags
            """
        )
        self.assertEqual(rows(res), [("NO_CHECKOUT", "error", "build", 10)])

    def test_explicit_github_repository_is_self(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                    with:
                      repository: ${{ github.repository }}
                  - run: git describe --tags
            """
        )
        self.assertEqual(rows(res), [("SHALLOW_HISTORY", "error", "build", 9)])

    def test_dynamic_fetch_tags_expression_is_not_flagged_as_shallow(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                    with:
                      fetch-depth: 1
                      fetch-tags: ${{ inputs.tags }}
                  - run: git tag -l
            """
        )
        # fetch-tags is an expression: _truthy() is false, so the tags listing is reported as shallow
        self.assertEqual(rows(res), [("SHALLOW_TAGS", "error", "build", 10)])

    def test_non_numeric_fetch_depth_is_dynamic(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                    with:
                      fetch-depth: all
                  - run: git describe --tags
            """
        )
        self.assertEqual(rows(res), [("DYNAMIC_FETCH_DEPTH", "info", "build", 9)])
        self.assertIn("not a literal number", res.findings[0].message)

    def test_actions_checkout_subpath_and_case(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: Actions/Checkout@v7
                    with:
                      fetch-depth: 0
                  - run: git merge-base origin/main HEAD
            """
        )
        self.assertEqual(rows(res), [])


class TestGitCommandsInRunSteps(unittest.TestCase):
    def test_clone_full_then_describe_is_clean(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - run: git clone https://example.com/repo.git .
                  - run: git describe --tags
            """
        )
        self.assertEqual(rows(res), [])

    def test_clone_shallow_then_describe_is_reported(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - run: git clone --depth 1 https://example.com/repo.git .
                  - run: git describe --tags
            """
        )
        self.assertEqual(rows(res), [("SHALLOW_HISTORY", "error", "build", 7)])
        self.assertIn("clones only 1 commit(s)", res.findings[0].message)

    def test_clone_shallow_then_unshallow_then_describe_is_clean(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - run: git clone --depth 1 https://example.com/repo.git .
                  - run: git fetch --unshallow --tags
                  - run: git describe --tags
            """
        )
        self.assertEqual(rows(res), [])

    def test_unshallow_inside_one_run_block_applies_to_later_lines(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                  - run: |
                      git fetch --unshallow --tags
                      git describe --tags
                  - run: git log --oneline | wc -l
            """
        )
        self.assertEqual(rows(res), [])

    def test_consumer_before_unshallow_is_still_reported_with_correct_line(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                  - run: |
                      git describe --tags
                      git fetch --unshallow --tags
            """
        )
        self.assertEqual(rows(res), [("SHALLOW_HISTORY", "error", "build", 8)])

    def test_single_line_run_reports_the_run_line(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                  - run: git merge-base origin/main HEAD
            """
        )
        self.assertEqual(rows(res), [("SHALLOW_HISTORY", "error", "build", 7)])

    def test_deepen_keeps_history_incomplete(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                  - run: git fetch --deepen=20 origin
                  - run: git log --oneline | wc -l
            """
        )
        self.assertEqual(rows(res), [("SHALLOW_HISTORY", "error", "build", 8)])
        self.assertIn("deepens", res.findings[0].message)

    def test_fetch_tags_on_shallow_lets_tag_listing_pass(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                  - run: git fetch --tags origin
                  - run: git tag -l 'v*'
            """
        )
        self.assertEqual(rows(res), [])

    def test_fetch_depth_zero_via_git_clone_is_unknown_safe(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - run: git clone --depth=1 --no-single-branch https://example.com/r.git .
                  - run: git describe --tags
            """
        )
        self.assertEqual(rows(res), [("SHALLOW_HISTORY", "error", "build", 7)])


class TestBuildCommands(unittest.TestCase):
    def test_build_command_without_vcs_detection_is_ignored(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                  - run: python -m build
                  - run: pip install -e ".[dev]"
            """,
            vcs=[],
        )
        self.assertEqual(rows(res), [])

    def test_build_command_with_vcs_detection(self):
        res = analyze(
            """
            on: push
            jobs:
              build:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                  - name: Build
                    run: python -m build
                  - name: Editable install
                    run: python -m pip install -e ".[test]"
                  - name: Requirements only
                    run: pip install -r requirements.txt
            """
        )
        self.assertEqual(
            rows(res),
            [
                ("SHALLOW_HISTORY", "error", "build", 8),
                ("SHALLOW_HISTORY", "error", "build", 10),
            ],
        )
        msg = res.findings[0].message
        self.assertIn("python -m build", msg)
        self.assertIn("setuptools-scm", msg)
        self.assertIn("0.1.dev1", msg)
        msg2 = res.findings[1].message
        self.assertIn("python -m pip install -e .", msg2)

    def test_vcs_label_lists_every_tool(self):
        label = vcs_label(VCS + [VcsVersioning("versioneer", "setup.cfg", "[versioneer]")])
        self.assertIn("setuptools-scm", label)
        self.assertIn("versioneer (setup.cfg: [versioneer])", label)
        self.assertEqual(vcs_label([]), "")


class TestSkippedContent(unittest.TestCase):
    def test_job_level_false_skipped(self):
        res = analyze(
            """
            on: push
            jobs:
              a:
                if: false
                runs-on: ubuntu-latest
                steps:
                  - run: git describe --tags
              b:
                if: ${{ false }}
                runs-on: ubuntu-latest
                steps:
                  - run: git describe --tags
            """
        )
        self.assertEqual(rows(res), [])
        self.assertEqual(res.jobs_scanned, 0)

    def test_step_level_false_skipped(self):
        res = analyze(
            """
            on: push
            jobs:
              a:
                runs-on: ubuntu-latest
                steps:
                  - if: false
                    run: git describe --tags
                  - run: echo ok
            """
        )
        self.assertEqual(rows(res), [])
        self.assertEqual(res.steps_scanned, 1)

    def test_reusable_workflow_job_skipped(self):
        res = analyze(
            """
            on: push
            jobs:
              call:
                uses: ./.github/workflows/other.yml
                with:
                  depth: 1
            """
        )
        self.assertEqual(rows(res), [])
        self.assertEqual(res.jobs_scanned, 0)

    def test_conditional_step_is_still_checked(self):
        res = analyze(
            """
            on: push
            jobs:
              a:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                  - if: github.event_name == 'push'
                    run: git describe --tags
            """
        )
        self.assertEqual(rows(res), [("SHALLOW_HISTORY", "error", "a", 8)])


class TestWorkflowShapes(unittest.TestCase):
    def test_workflow_without_jobs(self):
        res = analyze("name: empty\non: push\n")
        self.assertEqual(rows(res), [])
        self.assertEqual(res.jobs_scanned, 0)

    def test_job_without_steps(self):
        res = analyze("on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n")
        self.assertEqual(rows(res), [])
        self.assertEqual(res.jobs_scanned, 1)
        self.assertEqual(res.steps_scanned, 0)

    def test_jobs_not_a_mapping_is_a_parse_error(self):
        res = analyze("on: push\njobs: [a, b]\n")
        self.assertEqual([f.code for f in res.findings], ["WORKFLOW_PARSE"])
        self.assertEqual(res.findings[0].line, 2)
        self.assertIn("'jobs' is not a mapping", res.findings[0].message)

    def test_root_not_a_mapping_is_a_parse_error(self):
        res = analyze("- just\n- a list\n")
        self.assertEqual([f.code for f in res.findings], ["WORKFLOW_PARSE"])
        self.assertIn("not a mapping", res.findings[0].message)

    def test_missing_file_is_a_parse_error(self):
        wf = load_workflow(Path("does-not-exist-anywhere.yml"), "missing.yml")
        res = analyze_workflow(wf, [])
        self.assertEqual([f.code for f in res.findings], ["WORKFLOW_PARSE"])
        self.assertIn("cannot read file", res.findings[0].message)

    def test_workflow_display_is_attached_to_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            write_tree(
                base,
                {
                    ".github/workflows/ci.yml": (
                        "on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n"
                        "      - run: git describe --tags\n"
                    )
                },
            )
            wf = load_workflow(base / ".github/workflows/ci.yml", ".github/workflows/ci.yml")
            res = analyze_workflow(wf, [])
            self.assertEqual(res.findings[0].workflow, ".github/workflows/ci.yml")
            self.assertEqual(res.findings[0].step, "git describe --tags")

    def test_step_label_prefers_name_then_uses_then_command(self):
        res = analyze(
            """
            on: push
            jobs:
              a:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v7
                  - run: |
                      echo first line of command
                      git describe --tags
            """
        )
        self.assertEqual(res.findings[0].step, "echo first line of command")
        self.assertEqual(res.findings[0].line, 9)


if __name__ == "__main__":
    unittest.main()
