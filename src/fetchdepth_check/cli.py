"""Command line interface for fetchdepth-check."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

from . import __version__
from .engine import WorkflowResult, analyze_workflow
from .report import (
    Report,
    render_explain,
    render_github,
    render_json,
    render_rules_json,
    render_rules_text,
    render_text,
)
from .repo_meta import VcsVersioning, detect_vcs_versioning
from .workflows import display_path, find_workflows, guess_repo_root, load_workflow

_EPILOG = """\
examples:
  fetchdepth-check                     audit .github/workflows of the current repository
  fetchdepth-check path/to/repo        audit another repository
  fetchdepth-check .github/workflows/release.yml --strict
  fetchdepth-check . --format github   emit ::error annotations for a CI log
  fetchdepth-check --explain SHALLOW_HISTORY
"""


def build_parser():
    import argparse

    p = argparse.ArgumentParser(
        prog="fetchdepth-check",
        description=(
            "Offline static audit for GitHub Actions: find steps that read git history, tags or parent commits "
            "behind a shallow actions/checkout, where they fail or silently degrade."
        ),
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("paths", nargs="*", metavar="PATH",
                   help="repository directory or workflow file to audit (default: current directory)")
    p.add_argument("--format", choices=("text", "json", "github"), default="text", help="output format (default: text)")
    p.add_argument("--fail-on", choices=("error", "warning", "info", "never"), default=None,
                   help="lowest severity that makes the run exit 1 (default: error)")
    p.add_argument("--strict", action="store_true", help="shorthand for --fail-on warning")
    p.add_argument("--no-vcs-detect", action="store_true",
                   help="do not treat build/install commands as git-version readers")
    p.add_argument("--list-rules", action="store_true", help="list rule codes and default severities, then exit")
    p.add_argument("--explain", metavar="CODE", help="explain one rule code in detail, then exit")
    p.add_argument("--version", action="version", version=f"fetchdepth-check {__version__}")
    return p


def _err(msg: str) -> int:
    sys.stderr.write(f"fetchdepth-check: {msg}\n")
    return 2


def run(args) -> int:
    if args.list_rules:
        sys.stdout.write(render_rules_json() if args.format == "json" else render_rules_text())
        return 0
    if args.explain:
        text = render_explain(args.explain)
        if text is None:
            return _err(f"unknown rule code '{args.explain}' (see --list-rules)")
        sys.stdout.write(text)
        return 0

    if args.format not in ("text", "json", "github"):
        return _err(f"unsupported --format '{args.format}'")
    fail_on = args.fail_on or ("warning" if args.strict else "error")
    raw_targets = args.paths or ["."]

    results: list[WorkflowResult] = []
    notes: list[str] = []
    seen_files: set[Path] = set()
    repo_label = "."
    vcs_cache: dict[Path, list[VcsVersioning]] = {}
    vcs_for_report: list[VcsVersioning] = []
    first_repo = True

    def vcs_for(root: Path) -> list[VcsVersioning]:
        if args.no_vcs_detect:
            return []
        key = root.resolve()
        if key not in vcs_cache:
            vcs_cache[key] = detect_vcs_versioning(root)
        return vcs_cache[key]

    for raw in raw_targets:
        target = Path(raw)
        if not target.exists():
            return _err(f"path does not exist: {raw}")
        files, note = find_workflows(target)
        if note:
            notes.append(f"{raw}: {note}")
            continue
        if target.is_dir():
            base = target.resolve()
            label = raw if raw not in (".", "./") else "."
            repo_root = base
        else:
            repo_root = guess_repo_root(target)
            base = repo_root
            label = display_path(target, base=repo_root)
        vcs = vcs_for(repo_root)
        if first_repo:
            repo_label = label if target.is_dir() else "."
            vcs_for_report = vcs
            first_repo = False
        for wf_path in files:
            real = wf_path.resolve()
            if real in seen_files:
                continue
            seen_files.add(real)
            disp = display_path(wf_path, base=base) if target.is_dir() else label
            wf = load_workflow(wf_path, disp)
            results.append(analyze_workflow(wf, vcs))

    if not results and not notes:
        notes.append("no workflow files found (looked for .github/workflows/*.yml|*.yaml)")

    report = Report(
        results=results,
        repo_label=repo_label,
        vcs=vcs_for_report,
        notes=notes,
        fail_on=fail_on,
    )
    if args.format == "json":
        sys.stdout.write(render_json(report))
    elif args.format == "github":
        sys.stdout.write(render_github(report))
    else:
        sys.stdout.write(render_text(report))
    return 1 if report.failed() else 0


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    return run(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
