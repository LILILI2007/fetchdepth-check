"""Detect whether a repository derives its package version from git.

When a project uses setuptools-scm, hatch-vcs, pdm-backend's ``scm`` source,
uv-dynamic-versioning or versioneer, any build or install of the project reads
git tags and history.  In a shallow clone that read silently degrades: the
version falls back to a placeholder (``0.1.dev1+g...``) or the build fails only
when setuptools-scm is configured to fail on shallow repositories.

Detection is deliberately text based (no tomllib) so the tool keeps working on
Python 3.10 and never executes project code.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class VcsVersioning:
    tool: str       # short display name, e.g. "setuptools-scm"
    source: str     # repo-relative file that declared it
    evidence: str   # what in that file declared it


_HEADER_RE = re.compile(r"^\s*\[\[?([^\[\]]+?)\]\]?\s*(?:#.*)?$")


def _strip_comment(line: str) -> str:
    out = []
    quote: Optional[str] = None
    escaped = False
    for ch in line:
        if quote:
            out.append(ch)
            if escaped:
                escaped = False
                continue
            if ch == "\\" and quote == '"':
                escaped = True
                continue
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
            out.append(ch)
            continue
        if ch == "#":
            break
        out.append(ch)
    return "".join(out)


def _scan_toml(text: str) -> dict[str, list[str]]:
    """Return {table: [logical lines]} for a TOML document (best effort)."""
    tables: dict[str, list[str]] = {"": []}
    current = ""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        raw = _strip_comment(lines[i]).rstrip()
        i += 1
        if not raw.strip():
            continue
        m = _HEADER_RE.match(raw)
        if m and "=" not in raw.split("[", 1)[0]:
            current = m.group(1).strip()
            tables.setdefault(current, [])
            continue
        # join multi-line arrays / strings
        logical = raw.strip()
        while _unbalanced(logical) and i < len(lines):
            logical += " " + _strip_comment(lines[i]).rstrip().strip()
            i += 1
        tables.setdefault(current, []).append(logical)
    return tables


def _unbalanced(text: str) -> bool:
    depth = 0
    quote: Optional[str] = None
    escaped = False
    for ch in text:
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\" and quote == '"':
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
    return depth > 0 or quote is not None


def _kv(lines: list[str], key: str) -> Optional[str]:
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*=\s*(.+)$")
    for line in lines:
        m = pattern.match(line)
        if m:
            return m.group(1).strip()
    return None


def _quote_values(raw: str) -> list[str]:
    return [m.group(1) or m.group(2) for m in re.finditer(r'"([^"]*)"|\'([^\']*)\'', raw)]


def detect_vcs_versioning(root: Path) -> list[VcsVersioning]:
    """Return every git-derived versioning mechanism declared at ``root``."""
    found: list[VcsVersioning] = []
    seen: set[tuple[str, str]] = set()

    def add(tool: str, source: str, evidence: str) -> None:
        key = (tool, source)
        if key not in seen:
            seen.add(key)
            found.append(VcsVersioning(tool, source, evidence))

    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            text = pyproject.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        tables = _scan_toml(text)
        requires = " ".join(_quote_values(_kv(tables.get("build-system", []), "requires") or ""))
        dynamic_raw = _kv(tables.get("project", []), "dynamic") or ""
        dynamic_version = "version" in _quote_values(dynamic_raw)

        if "tool.setuptools_scm" in tables:
            add("setuptools-scm", "pyproject.toml", "[tool.setuptools_scm]")
        elif "setuptools-scm" in requires.replace("_", "-") and dynamic_version:
            add("setuptools-scm", "pyproject.toml", 'build-system requires "setuptools-scm" with dynamic version')

        hatch = tables.get("tool.hatch.version", [])
        hatch_source = (_kv(hatch, "source") or "").strip().strip("\"'")
        if hatch_source == "vcs":
            add("hatch-vcs", "pyproject.toml", '[tool.hatch.version] source = "vcs"')
        elif "hatch-vcs" in requires and dynamic_version:
            add("hatch-vcs", "pyproject.toml", 'build-system requires "hatch-vcs" with dynamic version')

        pdm = tables.get("tool.pdm.version", [])
        pdm_source = (_kv(pdm, "source") or "").strip().strip("\"'")
        if pdm_source == "scm":
            add("pdm-backend (scm)", "pyproject.toml", '[tool.pdm.version] source = "scm"')

        if "tool.uv-dynamic-versioning" in tables:
            add("uv-dynamic-versioning", "pyproject.toml", "[tool.uv-dynamic-versioning]")
        elif "uv-dynamic-versioning" in requires and dynamic_version:
            add("uv-dynamic-versioning", "pyproject.toml", 'build-system requires "uv-dynamic-versioning" with dynamic version')

        if "tool.versioneer" in tables:
            add("versioneer", "pyproject.toml", "[tool.versioneer]")

    setup_py = root / "setup.py"
    if setup_py.is_file():
        try:
            text = setup_py.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        if re.search(r"\buse_scm_version\b", text):
            add("setuptools-scm", "setup.py", "use_scm_version")

    setup_cfg = root / "setup.cfg"
    if setup_cfg.is_file():
        try:
            text = setup_cfg.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        if re.search(r"^\s*\[versioneer\]", text, re.MULTILINE):
            add("versioneer", "setup.cfg", "[versioneer]")

    if (root / "versioneer.py").is_file():
        add("versioneer", "versioneer.py", "versioneer.py present at the repository root")

    return found


def summary_line(items: list[VcsVersioning]) -> str:
    if not items:
        return "no git-derived versioning detected"
    return ", ".join(f"{v.tool} ({v.source}: {v.evidence})" for v in items)
