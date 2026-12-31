#!/usr/bin/env python3
"""Cross-check fetchdepth-check's static verdicts against real git behaviour.

The checker predicts, without running anything, whether a step that reads git
history / tags / parent commits will work given the fetch-depth and fetch-tags
of the preceding actions/checkout.  This script tests that prediction against
git itself:

1. it builds a small upstream repository with 7 commits, a side branch, a
   merge commit at HEAD and three tags (two lightweight, one annotated);
2. for every case it writes a synthetic workflow (checkout + run steps), runs
   the checker's analysis engine on it and records the predicted findings;
3. it recreates the same workspace with real ``git clone --depth`` /
   ``git fetch`` commands (the way actions/checkout fetches) and runs the
   consumer command there and in a full clone (the ground truth);
4. a case is consistent when
     * the checker predicts a finding  <=>  the shallow workspace behaves
       differently from the full clone (fails, or prints a different answer);
     * the checker predicts nothing    <=>  the shallow workspace produces
       exactly the same exit code and output as the full clone.

Exit code 0 when every case is consistent, 1 otherwise, 0 with a SKIP notice
when git is not installed.

Usage:  python tools/crosscheck_git.py [--verbose]
Needs only Python 3.10+ and git; no third-party packages, no network.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fetchdepth_check.engine import analyze_workflow  # noqa: E402
from fetchdepth_check.workflows import load_workflow  # noqa: E402

GIT = os.environ.get("GIT", "git")
UPSTREAM_COMMITS = 7
UPSTREAM_TAGS = ("v1.0.0", "v1.1.0", "v1.2.0")


def _find_git() -> str:
    path = shutil.which(GIT)
    if path:
        return path
    if shutil.which("git"):
        return "git"
    return ""


@dataclass(frozen=True)
class Case:
    name: str
    setup: str                        # workspace prepared by a setup function
    with_: tuple[tuple[str, str], ...]  # actions/checkout `with:` entries
    pre: tuple[str, ...]              # extra run steps before the consumer
    tool_cmd: str                     # consumer as written in the workflow
    argv: tuple[str, ...] | None = None   # argv for real git (default: tool_cmd split)
    lines: bool = False               # compare line count instead of raw output
    compare: str = "output"           # "output" | "exit"

    def argv_list(self) -> list[str]:
        if self.argv is not None:
            return list(self.argv)
        import shlex

        return shlex.split(self.tool_cmd)


CASES: tuple[Case, ...] = (
    # --- default checkout: fetch-depth: 1, no tags -------------------------
    Case("d1_describe", "depth1", (), (), "git describe --tags"),
    Case("d1_tag_list", "depth1", (), (), "git tag -l 'v*'"),
    Case("d1_rev_list_count", "depth1", (), (), "git rev-list --count HEAD"),
    Case(
        "d1_log_line_count",
        "depth1",
        (),
        (),
        "git log --oneline | wc -l",
        argv=("git", "log", "--oneline"),
        lines=True,
    ),
    Case("d1_head2_checkout", "depth1", (), (), "git checkout HEAD^2", compare="exit"),
    Case("d1_tilde2_checkout", "depth1", (), (), "git checkout HEAD~2", compare="exit"),
    # --- fetch-depth: 2 ----------------------------------------------------
    Case("d2_head2_checkout", "depth2", (("fetch-depth", "2"),), (), "git checkout HEAD^2", compare="exit"),
    Case("d2_head1_checkout", "depth2", (("fetch-depth", "2"),), (), "git checkout HEAD^", compare="exit"),
    Case("d2_tilde2_checkout", "depth2", (("fetch-depth", "2"),), (), "git checkout HEAD~2", compare="exit"),
    Case("d2_describe", "depth2", (("fetch-depth", "2"),), (), "git describe --tags"),
    Case("d2_tag_list", "depth2", (("fetch-depth", "2"),), (), "git tag -l 'v*'"),
    Case("d2_rev_list_count", "depth2", (("fetch-depth", "2"),), (), "git rev-list --count HEAD"),
    # --- fetch-depth: 3 ----------------------------------------------------
    Case("d3_tilde2_checkout", "depth3", (("fetch-depth", "3"),), (), "git checkout HEAD~2", compare="exit"),
    # --- fetch-tags: true on a shallow clone -------------------------------
    Case("d1t_tag_list", "depth1_tags", (("fetch-tags", "true"),), (), "git tag -l 'v*'"),
    Case("d1t_describe", "depth1_tags", (("fetch-tags", "true"),), (), "git describe --tags"),
    # --- fetch --unshallow --tags restores everything ----------------------
    Case("un_describe", "unshallow", (), ("git fetch --unshallow --tags origin",), "git describe --tags"),
    Case("un_rev_list_count", "unshallow", (), ("git fetch --unshallow --tags origin",), "git rev-list --count HEAD"),
    Case("un_tag_list", "unshallow", (), ("git fetch --unshallow --tags origin",), "git tag -l 'v*'"),
    Case(
        "un_head2_checkout",
        "unshallow",
        (),
        ("git fetch --unshallow --tags origin",),
        "git checkout HEAD^2",
        compare="exit",
    ),
    # --- a later fetch --depth=1 makes the clone shallow again -------------
    Case(
        "rs_rev_list_count",
        "reshallowed",
        (("fetch-depth", "2"),),
        ("git fetch --depth=1 origin",),
        "git rev-list --count HEAD",
    ),
    Case(
        "rs_describe",
        "reshallowed",
        (("fetch-depth", "2"),),
        ("git fetch --depth=1 origin",),
        "git describe --tags",
    ),
    # --- two branch tips fetched one commit deep (pull-request pattern) ----
    Case(
        "tb_merge_base",
        "two_branch_depth1",
        (("fetch-depth", "1"),),
        ("git fetch --depth=1 origin",),
        "git merge-base origin/main origin/topic",
    ),
    Case(
        "tb_diff_range",
        "two_branch_depth1",
        (("fetch-depth", "1"),),
        ("git fetch --depth=1 origin",),
        "git diff --name-only origin/main...origin/topic",
    ),
    Case(
        "tb_full_merge_base",
        "full",
        (("fetch-depth", "0"),),
        (),
        "git merge-base origin/main origin/topic",
    ),
    Case(
        "tb_full_diff_range",
        "full",
        (("fetch-depth", "0"),),
        (),
        "git diff --name-only origin/main...origin/topic",
    ),
    # --- fetch-depth: 0 gives everything -----------------------------------
    Case("full_describe", "full", (("fetch-depth", "0"),), (), "git describe --tags"),
    Case("full_tag_list", "full", (("fetch-depth", "0"),), (), "git tag -l 'v*'"),
    Case("full_rev_list_count", "full", (("fetch-depth", "0"),), (), "git rev-list --count HEAD"),
    Case("full_head2_checkout", "full", (("fetch-depth", "0"),), (), "git checkout HEAD^2", compare="exit"),
)


# ---------------------------------------------------------------------------
# git plumbing
# ---------------------------------------------------------------------------

class GitError(RuntimeError):
    pass


class Repo:
    """Runs git with an isolated configuration so user settings cannot interfere."""

    def __init__(self, workdir: Path, empty_config: Path):
        self.base = workdir
        self.env = os.environ.copy()
        self.env.update(
            {
                "GIT_CONFIG_GLOBAL": str(empty_config),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "Crosscheck Bot",
                "GIT_AUTHOR_EMAIL": "bot@example.invalid",
                "GIT_COMMITTER_NAME": "Crosscheck Bot",
                "GIT_COMMITTER_EMAIL": "bot@example.invalid",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_ASKPASS": "echo",
            }
        )

    def run(self, cwd: Path, *args: str, date: str | None = None) -> subprocess.CompletedProcess:
        env = self.env
        if date is not None:
            env = dict(env)
            env["GIT_AUTHOR_DATE"] = date
            env["GIT_COMMITTER_DATE"] = date
        return subprocess.run(
            [GIT, *args],
            cwd=str(cwd),
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
        )

    def must(self, cwd: Path, *args: str, date: str | None = None) -> subprocess.CompletedProcess:
        proc = self.run(cwd, *args, date=date)
        if proc.returncode != 0:
            raise GitError(f"git {' '.join(args)} failed ({proc.returncode}): {proc.stderr.strip()}")
        return proc


def _stamp(n: int) -> str:
    return f"2026-01-01T00:00:{n:02d}Z"


def _commit(repo: Repo, work: Path, n: int, message: str) -> None:
    repo.must(work, "add", "-A")
    repo.must(work, "commit", "-m", message, date=_stamp(n))


def build_upstream(repo: Repo, base: Path) -> Path:
    up = base / "upstream"
    up.mkdir()
    repo.must(up, "init", "-b", "main")
    (up / "a.txt").write_text("line 1\n", encoding="utf-8")
    _commit(repo, up, 1, "init")
    repo.must(up, "tag", "v1.0.0")
    (up / "a.txt").write_text("line 1\nline 2\n", encoding="utf-8")
    _commit(repo, up, 2, "second")
    repo.must(up, "tag", "-a", "v1.1.0", "-m", "release 1.1.0", date=_stamp(2))
    repo.must(up, "branch", "topic")
    (up / "b.txt").write_text("main one\n", encoding="utf-8")
    _commit(repo, up, 3, "main 1")
    repo.must(up, "tag", "v1.2.0")
    (up / "b.txt").write_text("main one\nmain two\n", encoding="utf-8")
    _commit(repo, up, 4, "main 2")
    repo.must(up, "checkout", "topic")
    (up / "c.txt").write_text("topic one\n", encoding="utf-8")
    _commit(repo, up, 5, "topic 1")
    (up / "c.txt").write_text("topic one\ntopic two\n", encoding="utf-8")
    _commit(repo, up, 6, "topic 2")
    repo.must(up, "checkout", "main")
    repo.must(up, "merge", "--no-ff", "topic", "-m", "merge topic", date=_stamp(7))

    # Sanity-check the fixture the whole cross-check rests on.
    count = repo.must(up, "rev-list", "--count", "HEAD").stdout.strip()
    tags = tuple(repo.must(up, "tag", "-l").stdout.split())
    parents = repo.must(up, "rev-list", "--parents", "-n", "1", "HEAD").stdout.split()
    if count != str(UPSTREAM_COMMITS) or tags != UPSTREAM_TAGS or len(parents) != 3:
        raise GitError(
            f"upstream fixture is wrong: count={count}, tags={tags}, merge parents={len(parents) - 1}"
        )
    return up


# ---------------------------------------------------------------------------
# workspace setups (emulate what actions/checkout leaves behind)
# ---------------------------------------------------------------------------

def _clone(repo: Repo, uri: str, dest: Path, *extra: str) -> None:
    repo.must(dest.parent, "clone", "--quiet", *extra, uri, str(dest))


def prepare_workspaces(repo: Repo, base: Path, upstream: Path) -> dict[str, Path]:
    uri = upstream.as_uri()
    ws = base / "workspaces"
    ws.mkdir()
    out: dict[str, Path] = {}

    def shallow(name: str, depth: int, tags: bool = False) -> Path:
        dest = ws / name
        _clone(repo, uri, dest, "--no-tags", "--depth", str(depth), "--single-branch")
        if tags:
            repo.must(dest, "fetch", "--quiet", "--depth", str(depth), "--tags", "origin")
        return dest

    out["depth1"] = shallow("depth1", 1)
    out["depth1_tags"] = shallow("depth1_tags", 1, tags=True)
    out["depth2"] = shallow("depth2", 2)
    out["depth3"] = shallow("depth3", 3)

    un = shallow("unshallow", 1)
    repo.must(un, "fetch", "--quiet", "--unshallow", "--tags", "origin")
    out["unshallow"] = un

    rs = shallow("reshallowed", 2)
    repo.must(rs, "fetch", "--quiet", "--depth=1", "origin")
    out["reshallowed"] = rs

    tb = ws / "two_branch_depth1"
    tb.mkdir()
    repo.must(tb, "init", "-b", "main")
    repo.must(tb, "remote", "add", "origin", uri)
    repo.must(
        tb,
        "fetch",
        "--quiet",
        "--no-tags",
        "--depth=1",
        "origin",
        "+refs/heads/main:refs/remotes/origin/main",
        "+refs/heads/topic:refs/remotes/origin/topic",
    )
    out["two_branch_depth1"] = tb

    full = ws / "full"
    _clone(repo, uri, full)
    out["full"] = full

    return out


# ---------------------------------------------------------------------------
# tool side
# ---------------------------------------------------------------------------

def render_workflow(case: Case) -> str:
    lines = [
        "on: push",
        "jobs:",
        "  crosscheck:",
        "    runs-on: ubuntu-latest",
        "    steps:",
        "      - uses: actions/checkout@v5",
    ]
    if case.with_:
        lines.append("        with:")
        for key, value in case.with_:
            lines.append(f"          {key}: {json.dumps(value)}")
    for cmd in case.pre:
        lines.append(f"      - run: {json.dumps(cmd)}")
    lines.append(f"      - run: {json.dumps(case.tool_cmd)}")
    return "\n".join(lines) + "\n"


def run_tool(case: Case, tmp: Path) -> tuple[list[tuple[str, str]], str]:
    """Analyse the synthetic workflow; returns ([(code, severity)], last_finding_message)."""
    path = tmp / f"wf_{case.name}.yml"
    path.write_text(render_workflow(case), encoding="utf-8", newline="\n")
    wf = load_workflow(path, path.name)
    result = analyze_workflow(wf, [])
    findings = [(f.code, f.severity) for f in result.findings]
    messages = "; ".join(f.message for f in result.findings)
    return findings, messages


# ---------------------------------------------------------------------------
# real git side
# ---------------------------------------------------------------------------

@dataclass
class Outcome:
    ok: bool
    value: str

    def describe(self) -> str:
        if not self.ok:
            return "fails"
        text = self.value.replace("\n", " | ")
        if len(text) > 60:
            text = text[:57] + "..."
        return f"ok {text!r}" if text != "" else "ok (no output)"


def execute(repo: Repo, work: Path, argv: list[str]) -> subprocess.CompletedProcess:
    return repo.run(work, *argv[1:])


def observe(repo: Repo, work: Path, case: Case) -> Outcome:
    proc = execute(repo, work, case.argv_list())
    if proc.returncode != 0:
        return Outcome(False, "")
    out = proc.stdout
    if case.lines:
        out = str(len(out.splitlines()))
    return Outcome(True, out.strip())


def copy_workspace(src: Path, dest: Path) -> None:
    shutil.copytree(src, dest, symlinks=True)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

@dataclass
class Row:
    case: Case
    findings: list[tuple[str, str]] = field(default_factory=list)
    messages: str = ""
    observed: Outcome | None = None
    truth: Outcome | None = None
    consistent: bool = True
    reason: str = ""


def _flagged(findings: list[tuple[str, str]]) -> bool:
    return any(sev in ("error", "warning") for _, sev in findings)


def run(verbose: bool) -> int:
    git_path = _find_git()
    if not git_path:
        print("SKIP: git executable not found; nothing was cross-checked.")
        return 0
    if git_path != GIT:
        os.environ["GIT"] = git_path
        globals()["GIT"] = git_path

    tmp = Path(tempfile.mkdtemp(prefix="fetchdepth-crosscheck-"))
    rows: list[Row] = []
    try:
        empty_cfg = tmp / "empty.gitconfig"
        empty_cfg.write_text("", encoding="utf-8")
        repo = Repo(tmp, empty_cfg)
        upstream = build_upstream(repo, tmp)
        workspaces = prepare_workspaces(repo, tmp, upstream)
        cases_dir = tmp / "cases"
        cases_dir.mkdir()

        for case in CASES:
            row = Row(case)
            row.findings, row.messages = run_tool(case, cases_dir)

            case_dir = cases_dir / case.name
            case_dir.mkdir()
            obs_dir = case_dir / "observed"
            truth_dir = case_dir / "truth"
            copy_workspace(workspaces[case.setup], obs_dir)
            copy_workspace(workspaces["full"], truth_dir)
            row.observed = observe(repo, obs_dir, case)
            row.truth = observe(repo, truth_dir, case)

            if case.compare == "output":
                same = row.observed.ok == row.truth.ok and (
                    not row.observed.ok or row.observed.value == row.truth.value
                )
            else:
                same = row.observed.ok == row.truth.ok
            flagged = _flagged(row.findings)
            row.consistent = flagged != same
            if same:
                row.reason = "same as full clone"
            else:
                row.reason = f"differs from full clone ({row.observed.describe()} vs {row.truth.describe()})"
            rows.append(row)
            shutil.rmtree(case_dir, ignore_errors=True)

        width = max(len(r.case.name) for r in rows)
        print(f"fetchdepth-check x real git {repo.must(tmp, '--version').stdout.strip()}")
        print(f"upstream: {UPSTREAM_COMMITS} commits, merge at HEAD, tags {', '.join(UPSTREAM_TAGS)}")
        print("")
        print(f"{'case'.ljust(width)}  {'tool verdict'.ljust(34)}  {'result'}")
        print(f"{'-' * width}  {'-' * 34}  {'-' * 6}")
        for row in rows:
            verdict = ", ".join(code for code, _ in row.findings) or "clean"
            status = "ok" if row.consistent else "MISMATCH"
            print(f"{row.case.name.ljust(width)}  {verdict.ljust(34)}  {status}")
            if verbose or not row.consistent:
                print(f"{' ' * width}    {row.case.tool_cmd}")
                print(f"{' ' * (width + 4)}git: {row.reason}")
                if verbose and row.messages:
                    print(f"{' ' * (width + 4)}why: {row.messages}")
        bad = [r for r in rows if not r.consistent]
        print("")
        print(f"{len(rows) - len(bad)}/{len(rows)} cases consistent with real git")
        if bad:
            print("MISMATCHES:")
            for r in bad:
                print(f"  - {r.case.name}: tool={r.findings or 'clean'}, git: {r.reason}")
            return 1
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cross-check fetchdepth-check verdicts against real git.")
    parser.add_argument("--verbose", "-v", action="store_true", help="show the finding messages and raw outputs")
    args = parser.parse_args(argv)
    try:
        return run(args.verbose)
    except GitError as exc:
        print(f"crosscheck failed: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
