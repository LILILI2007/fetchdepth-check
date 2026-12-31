"""Rule registry and finding record for fetchdepth-check."""
from __future__ import annotations

from dataclasses import dataclass, field

SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}


@dataclass(frozen=True)
class Rule:
    code: str
    default: str          # default severity: error | warning | info
    summary: str          # one-line description
    detail: str           # longer explanation (--explain)
    hint: str             # generic fix hint


RULES: tuple[Rule, ...] = (
    Rule(
        code="SHALLOW_HISTORY",
        default="error",
        summary="A step reads git history or tags that a shallow checkout does not have.",
        detail=(
            "actions/checkout fetches a single commit by default (fetch-depth: 1, fetch-tags: false). "
            "Commands such as `git describe`, `git merge-base`, `git diff <base>...HEAD`, `git rev-list --count`, "
            "`git shortlog`, `git blame` and range `git log`, build backends that derive the version from git "
            "(setuptools-scm, hatch-vcs, pdm-backend scm, uv-dynamic-versioning, versioneer), and actions such as "
            "GoReleaser or semantic-release read commits and tags that are simply absent from a shallow clone. "
            "The command then fails, or worse, silently degrades: setuptools-scm falls back to 0.1.dev1, "
            "`git diff ... || echo \"\"` yields an empty file list and the gated job passes without checking "
            "anything, and `git describe || echo 0.0.0` ships placeholder versions."
        ),
        hint=(
            "Add `with: fetch-depth: 0` to the actions/checkout step that feeds this step "
            "(or run `git fetch --unshallow --tags` before it)."
        ),
    ),
    Rule(
        code="SHALLOW_TAGS",
        default="error",
        summary="A step lists or reads git tags that the shallow checkout does not fetch.",
        detail=(
            "With fetch-depth > 0, actions/checkout does not fetch tags unless `fetch-tags: true` is set. "
            "`git tag --sort=-v:refname | tail -n1` and similar tag lookups therefore see an empty or partial tag "
            "list on the runner and compute the wrong next version. Note that `fetch-tags: true` alone fetches "
            "tag objects but does not deepen history: `git describe` still fails when the tag's commit is beyond "
            "the shallow boundary."
        ),
        hint=(
            "Use `with: fetch-depth: 0` (fetches all history for all branches and tags), or set "
            "`fetch-tags: true` when the step only lists tags."
        ),
    ),
    Rule(
        code="SHALLOW_DEPTH",
        default="error",
        summary="A step needs more commits of history than fetch-depth fetches (e.g. HEAD^, HEAD~N).",
        detail=(
            "`git checkout HEAD^2` (the common CodeQL pull-request pattern), `git checkout HEAD^` and "
            "`git checkout HEAD~N` need parent commits. The default fetch-depth: 1 contains no parent at all, and "
            "fetch-depth: N contains only N generations of commits, so the parent is outside the shallow boundary: "
            "git checkout fails with 'error: pathspec ... did not match any file(s) known to git' and rev-parse "
            "with 'fatal: ambiguous argument ... unknown revision'."
        ),
        hint=(
            "Set fetch-depth to at least the number of commits needed (2 for HEAD^ / HEAD^2, N+1 for HEAD~N); "
            "for merge commits HEAD^2, fetch-depth: 2 is the documented minimum."
        ),
    ),
    Rule(
        code="NO_CHECKOUT",
        default="error",
        summary="A step needs git history but the job never checks out the repository before it.",
        detail=(
            "Each job starts on an empty workspace. A step that runs `git describe`, a VCS-versioned build or a "
            "history-reading action before any actions/checkout (or git clone) has nothing to read."
        ),
        hint="Add an actions/checkout step with `fetch-depth: 0` before this step.",
    ),
    Rule(
        code="DYNAMIC_FETCH_DEPTH",
        default="info",
        summary="fetch-depth is an expression, so it cannot be verified statically.",
        detail=(
            "When fetch-depth is set from a matrix value, an input or any other `${{ ... }}` expression, the "
            "checker cannot know whether it evaluates to 0. The step still needs full history, so the risk stays "
            "until someone checks the value on every path that runs the step."
        ),
        hint="Make sure the expression evaluates to 0 for every job that runs this step, or hard-code fetch-depth: 0.",
    ),
    Rule(
        code="WORKFLOW_PARSE",
        default="warning",
        summary="The workflow uses YAML outside the supported subset and was not analysed.",
        detail=(
            "The bundled parser models the YAML subset GitHub Actions workflows use in practice. Anchors/aliases "
            "(&name / *name), tags and multi-line quoted scalars are rejected instead of guessed at. A file that "
            "cannot be parsed is reported here and skipped, so it never passes silently."
        ),
        hint="Remove anchors/aliases from the workflow file, or inspect it manually for shallow-checkout history reads.",
    ),
)

RULE_BY_CODE = {r.code: r for r in RULES}


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str
    message: str
    hint: str = ""
    workflow: str = ""
    line: int = 0
    job: str = ""
    step: str = ""
    extra: tuple[tuple[str, str], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict:
        d = {
            "code": self.code,
            "severity": self.severity,
            "workflow": self.workflow,
            "line": self.line,
            "job": self.job,
            "step": self.step,
            "message": self.message,
            "hint": self.hint,
        }
        for k, v in self.extra:
            d[k] = v
        return d


def make_finding(code: str, message: str, *, hint: str = "", severity: str | None = None, **where) -> Finding:
    rule = RULE_BY_CODE[code]
    return Finding(
        code=code,
        severity=severity or rule.default,
        message=message,
        hint=hint or rule.hint,
        workflow=where.get("workflow", ""),
        line=where.get("line", 0),
        job=where.get("job", ""),
        step=where.get("step", ""),
        extra=tuple(where.get("extra", ())),
    )
