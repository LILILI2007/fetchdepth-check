"""Output renderers: text, JSON, GitHub workflow annotations, rule listings."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Optional

from . import __version__
from .engine import WorkflowResult
from .repo_meta import VcsVersioning
from .rules import RULE_BY_CODE, RULES, SEVERITY_ORDER, Finding

SEVERITY_LABEL = {"error": "errors", "warning": "warnings", "info": "infos"}


@dataclass
class Report:
    results: list[WorkflowResult]
    repo_label: str = "."
    vcs: list[VcsVersioning] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    fail_on: str = "error"

    @property
    def findings(self) -> list[Finding]:
        out: list[Finding] = []
        for r in self.results:
            out.extend(r.findings)
        return out

    def counts(self) -> dict[str, int]:
        c = {"error": 0, "warning": 0, "info": 0}
        for f in self.findings:
            c[f.severity] = c.get(f.severity, 0) + 1
        return c

    def failed(self) -> bool:
        if self.fail_on == "never":
            return False
        limit = SEVERITY_ORDER[self.fail_on]
        return any(SEVERITY_ORDER.get(f.severity, 9) <= limit for f in self.findings)

    def totals(self) -> tuple[int, int, int]:
        jobs = sum(r.jobs_scanned for r in self.results)
        steps = sum(r.steps_scanned for r in self.results)
        return len(self.results), jobs, steps


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


# ---------------------------------------------------------------------------
# text
# ---------------------------------------------------------------------------

def render_text(report: Report) -> str:
    out: list[str] = []
    vcs_note = (
        ", ".join(f"{v.tool} ({v.source}: {v.evidence})" for v in report.vcs)
        if report.vcs
        else "none detected"
    )
    out.append(f"fetchdepth-check {__version__} — shallow-checkout audit for GitHub Actions")
    out.append(f"repo: {report.repo_label}  |  git-derived version: {vcs_note}")
    out.append("")

    for res in report.results:
        wf = res.workflow
        out.append(wf.display)
        if not res.findings:
            out.append(f"  ok  {_plural(res.jobs_scanned, 'job')}, {_plural(res.steps_scanned, 'step')} checked, no findings")
        for f in res.findings:
            where = f"  line {f.line}" if f.line else ""
            job = f"  job={f.job}" if f.job else ""
            step = f"  step={f.step!r}" if f.step else ""
            out.append(f"  [{f.severity}] {f.code}{where}{job}{step}")
            out.append(f"      {f.message}")
            if f.hint:
                out.append(f"      hint: {f.hint}")
        out.append("")

    c = report.counts()
    n_wf, n_jobs, n_steps = report.totals()
    out.append(
        f"{_plural(c['error'], 'error')}, {_plural(c['warning'], 'warning')}, {c['info']} info "
        f"across {_plural(n_wf, 'workflow')} ({_plural(n_jobs, 'job')}, {_plural(n_steps, 'step')})"
    )
    for note in report.notes:
        out.append(f"note: {note}")
    out.append("result: " + ("FAIL" if report.failed() else "PASS") + f" (fail-on: {report.fail_on})")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------

def to_json_dict(report: Report) -> dict:
    c = report.counts()
    n_wf, n_jobs, n_steps = report.totals()
    return {
        "tool": "fetchdepth-check",
        "version": __version__,
        "fail_on": report.fail_on,
        "repo": {
            "path": report.repo_label,
            "vcs_versioning": [
                {"tool": v.tool, "source": v.source, "evidence": v.evidence} for v in report.vcs
            ],
        },
        "workflows": [
            {
                "path": r.workflow.display,
                "jobs_scanned": r.jobs_scanned,
                "steps_scanned": r.steps_scanned,
                "findings": [f.to_dict() for f in r.findings],
            }
            for r in report.results
        ],
        "summary": {
            "errors": c["error"],
            "warnings": c["warning"],
            "infos": c["info"],
            "workflows": n_wf,
            "jobs": n_jobs,
            "steps": n_steps,
            "failed": report.failed(),
        },
        "notes": list(report.notes),
    }


def render_json(report: Report) -> str:
    return json.dumps(to_json_dict(report), indent=2, ensure_ascii=False) + "\n"


# ---------------------------------------------------------------------------
# GitHub workflow annotations
# ---------------------------------------------------------------------------

def _gh_escape_data(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _gh_escape_prop(text: str) -> str:
    return _gh_escape_data(text).replace(":", "%3A").replace(",", "%2C")


_GH_LEVEL = {"error": "error", "warning": "warning", "info": "notice"}


def render_github(report: Report) -> str:
    out: list[str] = []
    for res in report.results:
        wf = res.workflow.display
        for f in res.findings:
            level = _GH_LEVEL.get(f.severity, "notice")
            title = f"{f.code} (job {f.job}: {f.step})" if f.job else f.code
            props = [f"file={_gh_escape_prop(wf)}"]
            if f.line:
                props.append(f"line={f.line}")
            props.append(f"title={_gh_escape_prop(title)}")
            out.append(f"::{level} {','.join(props)}::{_gh_escape_data(f.message)}")
    for note in report.notes:
        out.append(f"::notice::{_gh_escape_data(note)}")
    return "\n".join(out) + ("\n" if out else "")


# ---------------------------------------------------------------------------
# rules
# ---------------------------------------------------------------------------

def render_rules_text() -> str:
    lines = [f"fetchdepth-check {__version__} — {len(RULES)} rules"]
    width = max(len(r.code) for r in RULES)
    for r in RULES:
        lines.append(f"  {r.code.ljust(width)}  {r.default.ljust(7)}  {r.summary}")
    return "\n".join(lines) + "\n"


def render_rules_json() -> str:
    return (
        json.dumps(
            [
                {"code": r.code, "default": r.default, "summary": r.summary, "hint": r.hint}
                for r in RULES
            ],
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )


def render_explain(code: str) -> Optional[str]:
    rule = RULE_BY_CODE.get(code.strip().upper())
    if rule is None:
        return None
    lines = [
        f"{rule.code}  (default severity: {rule.default})",
        "",
        rule.summary,
        "",
        _wrap(rule.detail, 100),
        "",
        "hint:",
        _wrap(rule.hint, 100),
    ]
    return "\n".join(lines) + "\n"


def _wrap(text: str, width: int) -> str:
    words = text.split()
    lines: list[str] = []
    cur = ""
    for w in words:
        if not cur:
            cur = w
        elif len(cur) + 1 + len(w) <= width:
            cur += " " + w
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return "\n".join(lines)
