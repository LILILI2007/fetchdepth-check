"""Workflow discovery and the workflow/job/step model."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .yaml_lite import Node, YamlError, is_false_literal, parse


@dataclass
class Step:
    index: int                  # 1-based position inside the job
    line: int
    name: str = ""
    uses: str = ""
    run: str = ""
    if_: str = ""
    with_: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)

    @property
    def label(self) -> str:
        if self.name:
            return self.name
        if self.uses:
            return self.uses
        first = " ".join(self.run.strip().splitlines()[0].split()) if self.run.strip() else ""
        return first[:60] if first else f"step {self.index}"

    @property
    def always_skipped(self) -> bool:
        return bool(self.if_) and is_false_literal(self.if_)


@dataclass
class Job:
    id: str
    line: int
    name: str = ""
    if_: str = ""
    steps: list[Step] = field(default_factory=list)
    reusable_uses: str = ""     # non-empty when the job calls a reusable workflow

    @property
    def label(self) -> str:
        return self.name or self.id

    @property
    def always_skipped(self) -> bool:
        return bool(self.if_) and is_false_literal(self.if_)


@dataclass
class Workflow:
    path: Path
    display: str
    jobs: list[Job] = field(default_factory=list)
    parse_error: str = ""
    parse_error_line: int = 0


def _scalar_map(node: Optional[Node]) -> dict[str, str]:
    out: dict[str, str] = {}
    if node is None or node.kind != "map":
        return out
    for k, v in node.items():
        if v.kind == "scalar":
            out[k] = v.as_str()
    return out


def load_workflow(path: Path, display: str) -> Workflow:
    """Parse one workflow file into the model; never raises for bad YAML."""
    wf = Workflow(path=path, display=display)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        wf.parse_error = f"cannot read file: {exc}"
        return wf
    try:
        root = parse(text)
    except YamlError as exc:
        wf.parse_error = exc.message
        wf.parse_error_line = exc.line
        return wf
    except RecursionError:  # pragma: no cover - pathological input
        wf.parse_error = "document is nested too deeply to parse"
        return wf
    if root.kind != "map":
        wf.parse_error = "workflow root is not a mapping"
        wf.parse_error_line = root.line
        return wf
    jobs_node = root.get("jobs")
    if jobs_node is None:
        return wf  # a workflow without jobs is valid YAML but has nothing to check
    if jobs_node.kind != "map":
        wf.parse_error = "'jobs' is not a mapping"
        wf.parse_error_line = jobs_node.line
        return wf
    for job_id, jn in jobs_node.items():
        if jn.kind != "map":
            continue
        job = Job(id=job_id, line=jn.line_of("runs-on") if jn.has("runs-on") else jn.line)
        job.name = jn.get_str("name")
        job.if_ = jn.get_str("if")
        job.reusable_uses = jn.get_str("uses")
        steps_node = jn.get("steps")
        if steps_node is not None and steps_node.kind == "seq":
            for idx, sn in enumerate(steps_node.seq(), 1):
                if sn.kind != "map":
                    continue
                step = Step(
                    index=idx,
                    line=sn.line_of("uses") if sn.has("uses") else (sn.line_of("run") if sn.has("run") else sn.line),
                    name=sn.get_str("name"),
                    uses=sn.get_str("uses"),
                    run=sn.get_str("run"),
                    if_=sn.get_str("if"),
                    with_=_scalar_map(sn.get("with")),
                    env=_scalar_map(sn.get("env")),
                )
                job.steps.append(step)
        wf.jobs.append(job)
    return wf


# ---------------------------------------------------------------------------
# discovery
# ---------------------------------------------------------------------------

def _workflow_files_in(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    files = [
        p for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() in (".yml", ".yaml")
    ]
    return sorted(files, key=lambda p: p.name.lower())


def find_workflows(target: Path) -> tuple[list[Path], str]:
    """Return (workflow files, note) for a directory or file target."""
    if target.is_file():
        return [target], ""
    if not target.is_dir():
        return [], ""
    candidates = [
        target / ".github" / "workflows",
        target / ".github",
    ]
    if target.name == "workflows":
        candidates.insert(0, target)
    for cand in candidates:
        files = _workflow_files_in(cand)
        if files:
            return files, ""
    return [], "no workflow files found (looked for .github/workflows/*.yml|*.yaml)"


_REPO_MARKERS = (".github", ".git", "pyproject.toml", "setup.py", "setup.cfg", "package.json")


def guess_repo_root(workflow_file: Path) -> Path:
    """Walk up from a workflow file to the repository root that owns it."""
    cur = workflow_file.resolve().parent
    for _ in range(10):
        if any((cur / marker).exists() for marker in _REPO_MARKERS):
            # .github itself is a marker; keep walking if we landed inside .github
            if cur.name != ".github" and cur.parent.name != ".github":
                return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    return workflow_file.resolve().parent


def display_path(path: Path, base: Optional[Path] = None) -> str:
    """Stable, forward-slash path for reports."""
    try:
        if base is not None:
            return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        pass
    try:
        rel = path.resolve().relative_to(Path.cwd().resolve())
        return rel.as_posix()
    except ValueError:
        return path.as_posix()
