import unittest

from tests.helpers import SRC  # noqa: F401
from fetchdepth_check.commands import (
    Effect,
    Requirement,
    scan_command,
    scan_effects,
    scan_build_requirements,
    scan_git_requirements,
    split_commands,
)
from fetchdepth_check.actions import action_name, classify_action, ACTIONS

VCS = "setuptools-scm (pyproject.toml: [tool.setuptools_scm])"


class TestSplitCommands(unittest.TestCase):
    def test_newlines_and_operators(self):
        script = "git fetch --unshallow && git describe --tags\npython -m build || true; echo done\n"
        cmds = split_commands(script)
        self.assertEqual(
            [(ln, c) for ln, c in cmds],
            [
                (1, "git fetch --unshallow"),
                (1, "git describe --tags"),
                (2, "python -m build"),
                (2, "true"),
                (2, "echo done"),
            ],
        )

    def test_blank_and_comment_lines_are_dropped(self):
        script = "# a comment\n\n   \necho ok # trailing\necho '# not a comment'\n"
        cmds = split_commands(script)
        self.assertEqual(cmds, [(4, "echo ok"), (5, "echo '# not a comment'")])

    def test_backslash_continuation_joins_lines(self):
        script = "git log \\\n  --oneline | wc -l\n"
        cmds = split_commands(script)
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0][0], 1)
        self.assertIn("git log", cmds[0][1])
        self.assertIn("wc -l", cmds[0][1])

    def test_pipe_is_kept_in_one_command(self):
        cmds = split_commands("git log --oneline | wc -l\n")
        self.assertEqual(len(cmds), 1)
        self.assertIn("| wc -l", cmds[0][1])

    def test_redirection_ampersand_is_not_a_separator(self):
        cmds = split_commands("make 2>&1 | tee log.txt\necho next\n")
        self.assertEqual(len(cmds), 2)
        self.assertIn("2>&1", cmds[0][1])
        self.assertEqual(cmds[1][1], "echo next")

    def test_lone_ampersand_separates(self):
        cmds = split_commands("sleep 1 & echo done\n")
        self.assertEqual([c for _, c in cmds], ["sleep 1", "echo done"])


class TestEffects(unittest.TestCase):
    def assertEffects(self, cmd, expected):
        self.assertEqual(scan_effects(cmd), expected)

    def test_fetch_unshallow_and_tags(self):
        self.assertEffects(
            "git fetch --unshallow --tags",
            [
                Effect("unshallow", None, "git fetch --unshallow --tags"),
                Effect("fetch_tags", None, "git fetch --unshallow --tags"),
            ],
        )

    def test_fetch_depth_equals(self):
        self.assertEffects(
            "git fetch --no-tags --depth=1 origin $BASE",
            [Effect("fetch_depth", 1, "git fetch --no-tags --depth=1 origin $BASE")],
        )

    def test_fetch_depth_separate_arg(self):
        self.assertEffects("git fetch --depth 5 origin main", [Effect("fetch_depth", 5, "git fetch --depth 5 origin main")])

    def test_fetch_deepen(self):
        self.assertEffects("git fetch --deepen=10 origin", [Effect("deepen", 10, "git fetch --deepen=10 origin")])

    def test_fetch_tags_only(self):
        self.assertEffects("git fetch origin main --tags", [Effect("fetch_tags", None, "git fetch origin main --tags")])

    def test_plain_fetch_changes_nothing(self):
        self.assertEffects("git fetch origin main", [])
        self.assertEffects("git pull --rebase", [])

    def test_clone_variants(self):
        self.assertEffects("git clone --depth 1 --branch release https://example.com/r.git", [Effect("clone_shallow", 1, "git clone --depth 1 --branch release https://example.com/r.git")])
        self.assertEffects("git clone --depth=2 https://example.com/r.git", [Effect("clone_shallow", 2, "git clone --depth=2 https://example.com/r.git")])
        self.assertEffects("git clone https://example.com/r.git", [Effect("clone_full", None, "git clone https://example.com/r.git")])
        self.assertEffects("git clone --filter=blob:none https://example.com/r.git", [Effect("clone_full", None, "git clone --filter=blob:none https://example.com/r.git")])

    def test_wrappers_and_env_assignments(self):
        self.assertEffects("FOO=1 git fetch --unshallow", [Effect("unshallow", None, "git fetch --unshallow")])
        self.assertEffects("sudo -u runner git fetch --unshallow", [Effect("unshallow", None, "git fetch --unshallow")])

    def test_non_top_level_git_is_not_an_effect(self):
        self.assertEffects("echo git fetch --unshallow", [])
        self.assertEffects("ls && git fetch --unshallow", [])
        self.assertEffects("pip install .", [])


class TestGitRequirements(unittest.TestCase):
    def reqs(self, cmd):
        return scan_git_requirements(cmd)

    def assertKinds(self, cmd, kinds):
        self.assertEqual([r.kind for r in self.reqs(cmd)], kinds, cmd)

    def test_describe_needs_history_and_tags(self):
        rs = self.reqs("git describe --tags --abbrev=0")
        self.assertEqual(len(rs), 1)
        self.assertEqual((rs[0].kind, rs[0].needs_tags, rs[0].source), ("history", True, "git"))

    def test_describe_inside_command_substitution(self):
        rs = self.reqs('VERSION="$(git describe --tags --abbrev=0)"')
        self.assertEqual([r.kind for r in rs], ["history"])
        self.assertTrue(rs[0].needs_tags)

    def test_git_with_global_options_and_path(self):
        rs = self.reqs("/usr/bin/git -C repo --no-pager describe --tags")
        self.assertEqual([r.kind for r in rs], ["history"])
        rs = self.reqs("git -c core.quotepath=false log --oneline | wc -l")
        self.assertEqual([r.kind for r in rs], ["history"])

    def test_diff_with_three_dot_range(self):
        rs = self.reqs('git diff --name-only "origin/${{ github.base_ref }}...HEAD" | grep -E "\\.py$" || echo ""')
        self.assertEqual([r.kind for r in rs], ["history"])
        self.assertIn("merge base", rs[0].detail)

    def test_diff_with_two_dot_and_remote_ref(self):
        self.assertKinds("git diff origin/main..HEAD --stat", ["history"])
        self.assertKinds("git diff origin/main --stat", ["history"])
        self.assertKinds("git diff @{upstream}...HEAD", ["history"])
        self.assertKinds("git diff $BASE_SHA...HEAD", ["history"])

    def test_diff_without_base_is_fine(self):
        self.assertEqual(self.reqs("git diff --name-only"), [])
        self.assertEqual(self.reqs("git diff --cached --stat"), [])

    def test_diff_with_parent_ref_needs_depth(self):
        rs = self.reqs("git diff --stat HEAD~2")
        self.assertEqual([(r.kind, r.depth) for r in rs], [("depth", 3)])

    def test_merge_base(self):
        self.assertKinds("git merge-base origin/main HEAD", ["history"])

    def test_log_counts_and_ranges(self):
        self.assertKinds("git log --oneline | wc -l", ["history"])
        self.assertKinds("git rev-list --count HEAD", ["history"])
        self.assertKinds("git log v1.0.0..HEAD --pretty=format:%s", ["history"])
        self.assertKinds("git log origin/main..HEAD", ["history"])
        self.assertKinds("git log --oneline | grep -c fix", ["history"])

    def test_single_commit_log_is_fine(self):
        self.assertEqual(self.reqs("git log -1 --format=%h"), [])
        self.assertEqual(self.reqs("git log -n 3 --oneline"), [])
        self.assertEqual(self.reqs("git log --oneline -1"), [])
        self.assertEqual(self.reqs("git log --oneline | head -5"), [])
        self.assertEqual(self.reqs("git rev-list --max-count=1 HEAD"), [])

    def test_blame_and_shortlog(self):
        self.assertKinds("git blame -L 1,5 src/a.py", ["history"])
        self.assertKinds("git shortlog -sn", ["history"])

    def test_tag_listing_vs_creation(self):
        self.assertKinds("git tag --sort=-v:refname | tail -n 1", ["tags"])
        self.assertKinds("git tag", ["tags"])
        self.assertKinds("git tag -l 'v*'", ["tags"])
        self.assertKinds("git tag --list", ["tags"])
        self.assertEqual(self.reqs("git tag v1.2.3"), [])
        self.assertEqual(self.reqs('git tag -a v1.2.3 -m "release"'), [])
        self.assertEqual(self.reqs("git tag -d v1.2.3"), [])
        self.assertEqual(self.reqs('git tag "v0.0.0-${{ github.run_number }}"'), [])

    def test_parent_commit_depth(self):
        self.assertEqual([(r.kind, r.depth) for r in self.reqs("git checkout HEAD^2")], [("depth", 2)])
        self.assertEqual([(r.kind, r.depth) for r in self.reqs("git checkout HEAD^")], [("depth", 2)])
        self.assertEqual([(r.kind, r.depth) for r in self.reqs("git checkout HEAD~4")], [("depth", 5)])
        self.assertEqual([(r.kind, r.depth) for r in self.reqs("git reset --hard HEAD^^")], [("depth", 3)])
        self.assertEqual([(r.kind, r.depth) for r in self.reqs("git show HEAD~1:README.md")], [("depth", 2)])

    def test_head_alone_is_fine(self):
        self.assertEqual(self.reqs("git rev-parse HEAD"), [])
        self.assertEqual(self.reqs("git rev-parse --short HEAD"), [])
        self.assertEqual(self.reqs("git checkout -b feature"), [])
        self.assertEqual(self.reqs("git status --short"), [])
        self.assertEqual(self.reqs("git config --get core.hooksPath"), [])

    def test_history_beats_depth_for_head_range(self):
        self.assertKinds("git log HEAD~1..HEAD --oneline", ["history"])

    def test_message_text_is_not_a_command(self):
        self.assertEqual(self.reqs('git commit -m "fix the git describe output"'), [])
        self.assertEqual(self.reqs("git commit -m 'mentions git tag --sort and git merge-base'"), [])
        self.assertEqual(self.reqs("echo 'git tag --sort=-v:refname'"), [])
        self.assertEqual(self.reqs('echo "run git describe locally"'), [])
        self.assertEqual(self.reqs("echo done"), [])

    def test_word_containing_git_is_not_a_command(self):
        self.assertEqual(self.reqs("legit describe --tags"), [])
        self.assertEqual(self.reqs("digit 5"), [])

    def test_dedupe_identical_requirements(self):
        rs = self.reqs("git describe --tags")
        self.assertEqual(len(rs), 1)


class TestBuildRequirements(unittest.TestCase):
    def assertBuild(self, cmd, expected_label_part):
        rs = scan_build_requirements(cmd, VCS)
        self.assertEqual(len(rs), 1, cmd)
        self.assertEqual(rs[0].kind, "history")
        self.assertEqual(rs[0].source, "build")
        self.assertTrue(rs[0].needs_tags)
        self.assertIn(expected_label_part, rs[0].detail)
        self.assertIn("setuptools-scm", rs[0].detail)

    def test_no_vcs_label_means_no_build_requirements(self):
        for cmd in ("python -m build", "pip install .", "uv sync", "python setup.py sdist"):
            self.assertEqual(scan_build_requirements(cmd, ""), [], cmd)

    def test_python_m_build(self):
        self.assertBuild("python -m build", "python -m build")
        self.assertBuild("python3.12 -m build --sdist --wheel", "python -m build")

    def test_pip_install_variants(self):
        self.assertBuild("pip install .", "pip install .")
        self.assertBuild("python -m pip install .", "python -m pip install .")
        self.assertBuild('python -m pip install -e ".[dev]"', "install -e .")
        self.assertBuild("pip install -e .", "install -e .")
        self.assertBuild("pip install --no-deps .[test]", "pip install .")
        self.assertBuild("pip3 install ./", "pip3 install .")
        self.assertBuild("pip wheel . --no-deps", "pip wheel .")
        self.assertBuild("uv pip install -e .", "uv pip install -e .")

    def test_pip_non_project_installs_are_fine(self):
        self.assertEqual(scan_build_requirements("pip install -e", VCS), [])
        self.assertEqual(scan_build_requirements("pip install build", VCS), [])
        self.assertEqual(scan_build_requirements("pip install wheel", VCS), [])
        self.assertEqual(scan_build_requirements("pip install --upgrade pip", VCS), [])
        self.assertEqual(scan_build_requirements("pip install -r requirements.txt", VCS), [])
        self.assertEqual(scan_build_requirements("pip install -r dev-requirements.txt", VCS), [])
        self.assertEqual(scan_build_requirements("pip install pytest requests", VCS), [])
        self.assertEqual(scan_build_requirements("pip download -d wheels -r requirements.txt", VCS), [])

    def test_other_builders(self):
        self.assertBuild("uv build", "uv build")
        self.assertBuild("uv sync --frozen", "uv sync")
        self.assertBuild("poetry build", "poetry build")
        self.assertBuild("hatch build", "hatch build")
        self.assertBuild("pdm build", "pdm build")
        self.assertBuild("python setup.py sdist bdist_wheel", "python setup.py sdist")
        self.assertBuild("python -m setuptools_scm", "python -m setuptools_scm")

    def test_non_build_commands_are_fine(self):
        for cmd in ("echo python -m build", "python -m pytest", "python -m pip --version", "uv run pytest", "make build", "npm install"):
            self.assertEqual(scan_build_requirements(cmd, VCS), [], cmd)

    def test_scan_command_combines_effects_and_requirements(self):
        res = scan_command("git describe --tags", VCS)
        self.assertEqual(res.effects, [])
        self.assertEqual([r.kind for r in res.requirements], ["history"])
        res = scan_command("python -m build", VCS)
        self.assertEqual([r.source for r in res.requirements], ["build"])
        res = scan_command("python -m build", "")
        self.assertEqual(res.requirements, [])


class TestActions(unittest.TestCase):
    def test_action_name_normalisation(self):
        self.assertEqual(action_name("Goreleaser/GoReleaser-Action@v7"), "goreleaser/goreleaser-action")
        self.assertEqual(action_name(" actions/checkout@v7 "), "actions/checkout")

    def test_known_actions(self):
        self.assertEqual(classify_action("goreleaser/goreleaser-action@v7").severity, "error")
        self.assertEqual(classify_action("goreleaser/goreleaser-action@v7").action, "goreleaser/goreleaser-action")
        self.assertEqual(classify_action("SonarSource/sonarqube-scan-action@v8").severity, "warning")
        self.assertEqual(classify_action("gittools/actions/gitversion/execute@v4").action, "gittools/actions/gitversion/execute")
        self.assertEqual(classify_action("cycjimmy/semantic-release-action@v4").severity, "error")

    def test_unknown_and_local_actions(self):
        self.assertIsNone(classify_action("actions/checkout@v7"))
        self.assertIsNone(classify_action("actions/setup-python@v6"))
        self.assertIsNone(classify_action("./.github/actions/local"))
        self.assertIsNone(classify_action("docker://alpine:3"))
        self.assertIsNone(classify_action(""))

    def test_gitversion_setup_is_not_flagged_only_execute(self):
        self.assertIsNone(classify_action("gittools/actions/gitversion/setup@v4"))

    def test_every_action_rule_has_https_evidence(self):
        for rule in ACTIONS:
            self.assertTrue(rule.evidence.startswith("https://"), rule.action)
            self.assertIn(rule.severity, ("error", "warning"))
            self.assertTrue(rule.what)
            self.assertEqual(rule.action, rule.action.lower())


class TestRequirementRecord(unittest.TestCase):
    def test_defaults(self):
        r = Requirement("history", "`git describe` reads tags")
        self.assertEqual((r.depth, r.needs_tags, r.source, r.severity, r.evidence), (0, False, "git", "", ""))


if __name__ == "__main__":
    unittest.main()
