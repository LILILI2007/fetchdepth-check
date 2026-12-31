"""Scan workflows: walk each job's steps and compare history readers with the
checkout state that actions/checkout and git commands establish."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Optional

from . import actions, commands
from .commands import Requirement
from .repo_meta import VcsVersioning
from .rules import Finding, make_finding
from .workflows import Job, Step, Workflow


@dataclass(frozen=True)
class CheckoutState:
    kind: str = "none"            # none | shallow | full | unknown
    depth: Optional[int] = None   # commits fetched when shallow (None = unknown)
    tags: bool = False            # are tags available?
    reason: str = ""              # sentence describing where the state comes from
    dynamic: str = ""             # expression when kind == "unknown"


def _truthy(value: str) -> bool:
    return (value or "").strip().strip("\"'").lower() in ("true", "yes", "on", "1")


def _short(cmd: str, limit: int = 80) -> str:
    s = " ".join(cmd.strip().split())
    if len(s) > limit:
        s = s[: limit - 3].rstrip() + "..."
    return s


# ---------------------------------------------------------------------------
# state transitions
# ---------------------------------------------------------------------------

def apply_checkout(state: CheckoutState, step: Step) -> CheckoutState:
    with_ = step.with_
    repository = (with_.get("repository") or "").strip()
    if repository and "${{" not in repository and repository not in ("github.repository",):
        # checking out some other repository does not give this workspace history
        return state
    raw_depth = (with_.get("fetch-depth") or "").strip()
    tags_flag = _truthy(with_.get("fetch-tags", ""))
    loc = f"actions/checkout at line {step.line}"

    if raw_depth == "":
        depth = 1
    elif "${{" in raw_depth or raw_depth.startswith("$"):
        return CheckoutState(
            kind="unknown",
            reason=f"{loc} sets fetch-depth to the expression `{raw_depth}`",
            dynamic=raw_depth,
        )
    else:
        try:
            depth = int(raw_depth)
        except ValueError:
            return CheckoutState(
                kind="unknown",
                reason=f"{loc} sets fetch-depth to `{raw_depth}`, which is not a literal number",
                dynamic=raw_depth,
            )

    if depth <= 0:
        return CheckoutState(
            kind="full",
            depth=0,
            tags=True,
            reason=f"{loc} uses fetch-depth: 0 (all history for all branches and tags)",
        )
    suffix = "the default fetch-depth: 1" if raw_depth == "" else f"fetch-depth: {depth}"
    tags_txt = "with fetch-tags: true" if tags_flag else "and does not fetch tags"
    return CheckoutState(
        kind="shallow",
        depth=depth,
        tags=tags_flag,
        reason=f"{loc} uses {suffix} {tags_txt}",
    )


def apply_effect(state: CheckoutState, eff: commands.Effect, line: int) -> CheckoutState:
    cmd = _short(eff.detail)
    where = f"`{cmd}` at line {line}"
    if eff.kind == "clone_full":
        return CheckoutState("full", 0, True, f"{where} clones the full history")
    if eff.kind == "clone_shallow":
        if eff.depth is not None:
            return CheckoutState("shallow", eff.depth, False, f"{where} clones only {eff.depth} commit(s) and no tags")
        return CheckoutState("shallow", None, False, f"{where} clones a shallow history")
    if eff.kind == "unshallow":
        return CheckoutState("full", 0, state.tags, f"{where} runs --unshallow and restores the full history")
    if eff.kind == "fetch_depth":
        if eff.depth is None:
            return CheckoutState("shallow", None, state.tags, f"{where} fetches with a shallow boundary again")
        if eff.depth <= 0:
            return CheckoutState("full", 0, state.tags, f"{where} fetches full history")
        return CheckoutState("shallow", eff.depth, state.tags, f"{where} fetches with --depth={eff.depth}, making the clone shallow again")
    if eff.kind == "deepen":
        return CheckoutState(
            "shallow",
            None,
            state.tags,
            f"{where} only deepens the clone by a bounded amount, so history stays incomplete",
        )
    if eff.kind == "fetch_tags":
        if state.kind in ("shallow", "full"):
            return replace(state, tags=True, reason=state.reason + f"; {where} fetches tags")
        return state
    return state


# ---------------------------------------------------------------------------
# findings
# ---------------------------------------------------------------------------

def _consequence(detail: str) -> str:
    d = detail.lower()
    if "describe" in d:
        return (
            "no tag is reachable on the fetched slice: git exits with 'No names found, cannot describe anything' "
            "or computes a version from the wrong tag"
        )
    if "merge base" in d or "common ancestor" in d:
        return (
            "the merge base is not in the fetched history: git diff fails with 'no merge base' "
            "(git merge-base exits 1 with no output), and behind `|| echo \"\"` the step receives "
            "an empty result and quietly skips its work"
        )
    if "walks or counts commits" in d:
        return "only the fetched commits are visible, so the derived counts and ranges come out wrong"
    if "counts commits" in d:
        return "the count only covers the fetched commits, so the derived number is wrong"
    if "walks a commit range" in d or "base commit" in d or "diffs against" in d:
        return "commits before the shallow boundary are missing, so the range cannot be resolved"
    if "attributes lines" in d:
        return "only the fetched slice is visible, so lines outside it are blamed to the boundary commit"
    if "summarizes" in d:
        return "only the fetched commits are summarized"
    return "the commits or tags it reads are not in the shallow clone"


def _evaluate(req: Requirement, state: CheckoutState, job: Job, step: Step, line: int) -> Optional[Finding]:
    where = f"job `{job.id}`, step '{step.label}' (line {line})"

    if state.kind == "full":
        if req.kind == "tags" and not state.tags:
            return make_finding(
                "SHALLOW_TAGS",
                f"{where}: {req.detail}. The checkout has the full history but does not fetch tags.",
                severity=req.severity or None,
                line=line,
                job=job.id,
                step=step.label,
            )
        return None

    if state.kind == "none":
        return make_finding(
            "NO_CHECKOUT",
            f"{where}: {req.detail}. No actions/checkout (or git clone) of this repository runs before it in "
            f"this job, and every job starts on an empty workspace.",
            line=line,
            job=job.id,
            step=step.label,
        )

    if state.kind == "unknown":
        return make_finding(
            "DYNAMIC_FETCH_DEPTH",
            f"{where}: {req.detail}. But {state.reason}, so it cannot be verified statically. Make sure the "
            f"expression evaluates to 0 on every job that reaches this step.",
            line=line,
            job=job.id,
            step=step.label,
        )

    # shallow
    if req.kind == "history":
        if req.source == "build":
            tail = (
                f" But {state.reason}: the build cannot see tags or commits before the shallow boundary, so the "
                f"version silently falls back to a placeholder (for example setuptools-scm's 0.1.dev1) or the build "
                f"fails outright."
            )
        elif req.source == "action":
            tail = (
                f" But {state.reason}, so the action runs against an incomplete history "
                f"(documented requirement: {req.evidence})."
            )
        else:
            tail = f" But {state.reason}, so {_consequence(req.detail)}."
        return make_finding(
            "SHALLOW_HISTORY",
            f"{where}: {req.detail}.{tail}",
            severity=req.severity or None,
            line=line,
            job=job.id,
            step=step.label,
        )

    if req.kind == "tags":
        if state.tags:
            return None
        return make_finding(
            "SHALLOW_TAGS",
            f"{where}: {req.detail}. But {state.reason}, so the tag list on the runner is empty or partial "
            f"(fetch-tags defaults to false whenever fetch-depth > 0).",
            severity=req.severity or None,
            line=line,
            job=job.id,
            step=step.label,
        )

    if req.kind == "depth":
        if state.depth is not None and state.depth >= req.depth:
            return None
        return make_finding(
            "SHALLOW_DEPTH",
            f"{where}: {req.detail}. But {state.reason}, so the parent commit lies outside the shallow boundary: "
            f"git checkout fails with 'error: pathspec ... did not match any file(s) known to git' and rev-parse "
            f"with 'fatal: ambiguous argument ... unknown revision'.",
            severity=req.severity or None,
            line=line,
            job=job.id,
            step=step.label,
        )
    return None


# ---------------------------------------------------------------------------
# workflow analysis
# ---------------------------------------------------------------------------

@dataclass
class WorkflowResult:
    workflow: Workflow
    findings: list[Finding]
    jobs_scanned: int = 0
    steps_scanned: int = 0


def vcs_label(vcs: list[VcsVersioning]) -> str:
    if not vcs:
        return ""
    return "; ".join(f"{v.tool} ({v.source}: {v.evidence})" for v in vcs)


def analyze_workflow(wf: Workflow, vcs: list[VcsVersioning]) -> WorkflowResult:
    result = WorkflowResult(workflow=wf, findings=[])
    if wf.parse_error:
        result.findings.append(
            make_finding(
                "WORKFLOW_PARSE",
                f"{wf.display}: workflow was not analysed: {wf.parse_error}. Reported instead of silently passing.",
                workflow=wf.display,
                line=wf.parse_error_line or 1,
            )
        )
        return result

    label = vcs_label(vcs)
    for job in wf.jobs:
        if job.reusable_uses or job.always_skipped:
            continue
        result.jobs_scanned += 1
        state = CheckoutState()
        for step in job.steps:
            if step.always_skipped:
                continue
            result.steps_scanned += 1
            uses = step.uses.strip()
            if uses:
                name = actions.action_name(uses)
                if name == "actions/checkout" or name.startswith("actions/checkout/"):
                    state = apply_checkout(state, step)
                    continue
                rule = actions.classify_action(uses)
                if rule is not None:
                    req = Requirement(
                        kind="history",
                        detail=f"`{uses.split('@', 1)[0]}` needs the full git history: {rule.what}",
                        needs_tags=True,
                        source="action",
                        severity=rule.severity,
                        evidence=rule.evidence,
                    )
                    f = _evaluate(req, state, job, step, step.line)
                    if f is not None:
                        result.findings.append(replace(f, workflow=wf.display))
                continue

            if not step.run.strip():
                continue
            script = step.run
            start_line = step.line + 1 if "\n" in script else step.line
            for rel_line, cmd in commands.split_commands(script):
                line_no = start_line + rel_line - 1
                scanned = commands.scan_command(cmd, label)
                for eff in scanned.effects:
                    state = apply_effect(state, eff, line_no)
                for req in scanned.requirements:
                    f = _evaluate(req, state, job, step, line_no)
                    if f is not None:
                        result.findings.append(replace(f, workflow=wf.display))

    # dedupe identical findings and order by severity then position
    seen: set[tuple] = set()
    unique: list[Finding] = []
    for f in result.findings:
        key = (f.code, f.severity, f.line, f.job, f.step, f.message)
        if key not in seen:
            seen.add(key)
            unique.append(f)
    result.findings = unique
    return result


def sort_findings(findings: list[Finding]) -> list[Finding]:
    from .rules import SEVERITY_ORDER

    return sorted(findings, key=lambda f: (SEVERITY_ORDER.get(f.severity, 9), f.workflow, f.line, f.code))
