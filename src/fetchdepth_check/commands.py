"""Classify shell commands inside ``run:`` steps.

Two things are extracted from every command:

* **effects** - commands that establish or change what history the workspace
  has: ``git clone [--depth N]``, ``git fetch --unshallow``,
  ``git fetch --depth N``, ``git fetch --deepen=N``, ``git fetch --tags``;
* **requirements** - commands that read history, tags or parent commits:
  ``git describe`` / ``git merge-base`` / ``git diff <base>...HEAD`` /
  ``git rev-list --count`` / range ``git log`` / ``git blame`` / ``git tag``
  listings / ``HEAD^`` / ``HEAD~N``, build or install commands of a project
  whose version comes from git, and (via :mod:`actions`) history-reading
  actions.

Detection is lexical and static; nothing is executed.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class Effect:
    kind: str                     # clone_full | clone_shallow | unshallow | fetch_depth | deepen | fetch_tags
    depth: Optional[int] = None   # commit count for shallow effects (None = unknown/partial)
    detail: str = ""              # the command that caused it


@dataclass(frozen=True)
class Requirement:
    kind: str                     # history | tags | depth
    detail: str                   # human-readable description of the reader
    depth: int = 0                # minimum commits for kind == "depth"
    needs_tags: bool = False      # history reader that also needs tags
    source: str = "git"           # git | build | action
    severity: str = ""            # optional override (actions table)
    evidence: str = ""            # documentation URL for action rules


@dataclass
class ScanResult:
    effects: list[Effect] = field(default_factory=list)
    requirements: list[Requirement] = field(default_factory=list)


# ---------------------------------------------------------------------------
# shell splitting
# ---------------------------------------------------------------------------

def _strip_shell_comment(text: str) -> str:
    quote: Optional[str] = None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            if quote == '"' and ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or text[i - 1] in " \t"):
            return text[:i]
        i += 1
    return text


def _split_top(text: str) -> list[str]:
    """Split on newlines, ';', '&&', '||' and lone '&' outside quotes.

    Single '|' is kept so pipelines like ``git log --oneline | wc -l`` stay
    together for classification.
    """
    parts: list[str] = []
    cur: list[str] = []
    quote: Optional[str] = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote:
            cur.append(ch)
            if quote == '"' and ch == "\\" and i + 1 < n:
                cur.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            cur.append(ch)
            i += 1
            continue
        if text.startswith("&&", i) or text.startswith("||", i):
            parts.append("".join(cur))
            cur = []
            i += 2
            continue
        if ch in ";\n":
            parts.append("".join(cur))
            cur = []
            i += 1
            continue
        if ch == "&":
            prev = text[i - 1] if i > 0 else " "
            nxt = text[i + 1] if i + 1 < n else " "
            if prev not in "<>" and nxt != ">" and prev != ">":
                parts.append("".join(cur))
                cur = []
                i += 1
                continue
        cur.append(ch)
        i += 1
    parts.append("".join(cur))
    return parts


def split_commands(script: str) -> list[tuple[int, str]]:
    """Return (line number relative to the script, simple command) pairs."""
    lines = script.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    logical: list[tuple[int, str]] = []
    buf = ""
    start = 0
    for idx, line in enumerate(lines, 1):
        if buf == "":
            start = idx
        r = line.rstrip()
        if r.endswith("\\") and not r.endswith("\\\\"):
            buf += r[:-1] + " "
            continue
        buf += line
        logical.append((start, buf))
        buf = ""
    if buf:
        logical.append((start, buf))
    out: list[tuple[int, str]] = []
    for ln, text in logical:
        cleaned = _strip_shell_comment(text).strip()
        if not cleaned:
            continue
        for part in _split_top(cleaned):
            p = part.strip()
            if p:
                out.append((ln, p))
    return out


def _tokens(text: str) -> list[str]:
    try:
        return shlex.split(text, posix=True)
    except ValueError:
        return text.split()


def _basename(token: str) -> str:
    return token.replace("\\", "/").rsplit("/", 1)[-1].lower()


_ENV_ASSIGN_RE = re.compile(r'^(?:[A-Za-z_][A-Za-z0-9_]*=(?:"[^"]*"|\'[^\']*\'|\S*)\s+)+')
_WRAPPERS = {"sudo", "env", "command", "time", "exec", "nohup", "nice"}
_WRAPPER_OPTS_RE = re.compile(r"^(?:-(?:[iu]\s+\S+|[A-Za-z]+)\s+)+")


def _strip_wrappers(cmd: str) -> str:
    """Drop leading env assignments and wrapper commands (sudo, env, time...)."""
    s = cmd.strip()
    for _ in range(8):
        s2 = s.lstrip("({! \t")
        s2 = _ENV_ASSIGN_RE.sub("", s2)
        m = re.match(r"^([A-Za-z_][\w.-]*)\s+(.*)$", s2)
        if m and m.group(1) in _WRAPPERS:
            rest = _WRAPPER_OPTS_RE.sub("", m.group(2))
            s2 = rest
        if s2 == s:
            return s2
        s = s2
    return s


# ---------------------------------------------------------------------------
# git argument helpers
# ---------------------------------------------------------------------------

_GIT_GLOBAL_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"}


def _parse_git_args(tokens: list[str]) -> tuple[Optional[str], list[str]]:
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t in _GIT_GLOBAL_WITH_VALUE:
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        return t.lower(), tokens[i + 1 :]
    return None, []


def _opt_value(args: list[str], name: str) -> Optional[str]:
    for idx, t in enumerate(args):
        if t == name and idx + 1 < len(args):
            return args[idx + 1]
        if t.startswith(name + "="):
            return t.split("=", 1)[1]
    return None


def _as_int(value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(str(value).strip().strip("\"'"))
    except (TypeError, ValueError):
        return None


_GEN_RE = re.compile(r"(?<![A-Za-z0-9_./-])(?:HEAD|@)((?:~\d*|\^\d*)+)")
_GEN_PART_RE = re.compile(r"~(\d*)|\^(\d*)")


def generation_need(args: list[str]) -> int:
    """Minimum commit count needed by HEAD^, HEAD~N, @{...} style references."""
    text = " ".join(args)
    best = 0
    for m in _GEN_RE.finditer(text):
        steps = 0
        for part in _GEN_PART_RE.finditer(m.group(1)):
            if part.group(1) is not None:
                steps += int(part.group(1)) if part.group(1) else 1
            else:
                steps += 1
        need = steps + 1
        if need > best:
            best = need
    return best


def _clean_tail(tail: str) -> str:
    s = " ".join(tail.strip().split())
    while s.endswith(")") and s.count(")") > s.count("("):
        s = s[:-1].rstrip()
    if len(s) > 110:
        s = s[:107].rstrip() + "..."
    return s


def _diff_has_base(args: list[str]) -> bool:
    joined = " ".join(args)
    if "..." in joined or ".." in joined:
        return True
    if re.search(r"(?:^|\s)(?:origin|upstream)/\S+", joined):
        return True
    if "@{" in joined:
        return True
    if "${{" in joined or re.search(r"\$\{?[A-Za-z_]", joined):
        return True
    return False


_RANGE_RE = re.compile(r"(?:^|\s)(?:origin|upstream)/\S+|\.\.|@\{|\$\{\{|\$\{?[A-Za-z_]")
_SINGLE_RE = re.compile(r"(?:^|\s)(?:-\d+|--max-count(?:=|\s+)\d+|-n\s*\d+)(?=\s|$)")
_COUNT_PIPE_RE = re.compile(r"\|\s*wc\s+-l\b|\bgrep\s+(?:-[A-Za-z]*c|--count)\b")


# ---------------------------------------------------------------------------
# git consumers
# ---------------------------------------------------------------------------

def _classify_git(tail: str, args: list[str], sub: str) -> list[Requirement]:
    snippet = _clean_tail(tail)
    args_text = " ".join(args)
    hist: Optional[str] = None
    needs_tags = False
    tags_detail: Optional[str] = None

    if sub == "describe":
        hist = f"`{snippet}` reads the tags on the commit history"
        needs_tags = True
    elif sub == "merge-base":
        hist = f"`{snippet}` needs the common ancestor commits of both refs"
    elif sub == "diff":
        if _diff_has_base(args):
            if "..." in args_text:
                hist = f"`{snippet}` computes the merge base of the two refs"
            else:
                hist = f"`{snippet}` needs the base commit it diffs against"
            needs_tags = bool(re.search(r"(?:^|\s)(?:origin|upstream)/\S+|@\{|\$\{?[A-Za-z_]", args_text))
    elif sub == "log":
        countish = bool(_COUNT_PIPE_RE.search(tail))
        rangeish = bool(_RANGE_RE.search(args_text))
        single = bool(_SINGLE_RE.search(args_text))
        if countish and not rangeish:
            hist = (
                f"`{snippet}` counts commits; a shallow clone only contains the fetched slice "
                f"so the count is wrong (it is 1 at fetch-depth: 1)"
            )
        elif rangeish:
            hist = f"`{snippet}` walks a commit range that reaches beyond the shallow boundary"
        elif not single:
            hist = None  # bare `git log` / `git log -1` are not data reads
    elif sub == "rev-list":
        single = bool(_SINGLE_RE.search(args_text))
        if not single:
            hist = f"`{snippet}` walks or counts commits across history"
    elif sub in ("shortlog", "blame", "annotate"):
        if sub == "shortlog":
            hist = f"`{snippet}` summarizes the commit history"
        else:
            hist = f"`{snippet}` attributes lines to commits; a shallow clone blames everything to the boundary commit"
    elif sub == "tag":
        creating = any(
            a in ("-a", "-s", "-m", "-F", "-u", "-d", "--delete", "--annotate", "--sign", "--file", "--local-user", "--cleanup", "-f", "--force")
            for a in args
        )
        listing = any(
            a in ("-l", "--list", "--verify")
            or a.startswith(("-l", "--list", "--sort", "--contains", "--no-contains", "--merged", "--no-merged", "--points-at", "--format", "-n"))
            for a in args
        )
        piped = "|" in tail
        if creating and not listing:
            pass
        elif args and not listing and not piped:
            pass  # `git tag v1.2.3` creates a tag
        else:
            tags_detail = f"`{snippet}` reads the tag list of the repository"

    reqs: list[Requirement] = []
    if hist:
        reqs.append(Requirement("history", hist, needs_tags=needs_tags, source="git"))
        return reqs
    depth = generation_need(args)
    if depth > 1:
        reqs.append(
            Requirement(
                "depth",
                f"`{snippet}` needs at least {depth} commits of history",
                depth=depth,
                source="git",
            )
        )
        return reqs
    if tags_detail:
        reqs.append(Requirement("tags", tags_detail, source="git"))
    return reqs


_GIT_TOKEN_RE = re.compile(r"(?<![\w.-])(?:[\w./\\-]*[/\\])?git(?:\.exe)?(?=\s)")


def _is_literal_text(cmd: str, pos: int) -> bool:
    """True when ``pos`` sits inside a quoted string literal.

    ``git commit -m "describe the git describe output"`` is a message, not a
    command. Command substitutions inside double quotes (``V="$(git describe)"``)
    still count as commands.
    """
    in_single = False
    in_double = False
    double_start = -1
    i = 0
    while i < pos:
        ch = cmd[i]
        if in_single:
            if ch == "'":
                in_single = False
        elif in_double:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_double = False
        else:
            if ch == "'":
                in_single = True
            elif ch == '"':
                in_double = True
                double_start = i
        i += 1
    if in_single:
        return True
    if in_double:
        seg = cmd[double_start + 1 : pos]
        opens = seg.rfind("$(")
        if opens == -1:
            return True
        inner = seg[opens + 2 :]
        return inner.count(")") > inner.count("(")
    return False


def scan_git_requirements(cmd: str) -> list[Requirement]:
    reqs: list[Requirement] = []
    seen: set[tuple] = set()
    for m in _GIT_TOKEN_RE.finditer(cmd):
        if _is_literal_text(cmd, m.start()):
            continue
        tail = cmd[m.start() :]
        toks = _tokens(tail)
        if not toks or _basename(toks[0]) not in ("git", "git.exe"):
            continue
        sub, args = _parse_git_args(toks[1:])
        if not sub:
            continue
        for r in _classify_git(tail, args, sub):
            key = (r.kind, r.detail)
            if key not in seen:
                seen.add(key)
                reqs.append(r)
    return reqs


# ---------------------------------------------------------------------------
# git state-changing commands (top-level only)
# ---------------------------------------------------------------------------

def scan_effects(cmd: str) -> list[Effect]:
    head = _strip_wrappers(cmd)
    toks = _tokens(head)
    if not toks or _basename(toks[0]) not in ("git", "git.exe"):
        return []
    if "|" in toks:
        toks = toks[: toks.index("|")]
    sub, args = _parse_git_args(toks[1:])
    if not sub:
        return []
    described = _clean_tail(head)
    if sub == "clone":
        if "--unshallow" in args:  # not a clone option; ignore
            return []
        if any(a == "--shallow-since" or a.startswith("--shallow-since=") or a == "--shallow-exclude" or a.startswith("--shallow-exclude=") for a in args):
            return [Effect("clone_shallow", None, described)]
        raw_depth = _opt_value(args, "--depth")
        if raw_depth is not None:
            depth = _as_int(raw_depth)
            if depth == 0:
                return [Effect("clone_full", None, described)]
            return [Effect("clone_shallow", depth, described)]
        return [Effect("clone_full", None, described)]
    if sub == "fetch":
        effects: list[Effect] = []
        if "--unshallow" in args:
            effects.append(Effect("unshallow", None, described))
        raw_depth = _opt_value(args, "--depth")
        if raw_depth is not None:
            effects.append(Effect("fetch_depth", _as_int(raw_depth), described))
        else:
            raw_deepen = _opt_value(args, "--deepen")
            if raw_deepen is not None:
                effects.append(Effect("deepen", _as_int(raw_deepen), described))
            elif any(a.startswith("--shallow-since") or a.startswith("--shallow-exclude") for a in args):
                effects.append(Effect("deepen", None, described))
        if "--tags" in args:
            effects.append(Effect("fetch_tags", None, described))
        return effects
    return []


# ---------------------------------------------------------------------------
# build / install commands of git-versioned projects
# ---------------------------------------------------------------------------

_SELF_TARGET_RE = re.compile(r"^\.(?:\[[^\]]*\])?$|^\./\.?\[[^\]]*\]$")
_PIP_VALUE_OPTS = {
    "-r", "--requirement", "-c", "--constraint", "-f", "--find-links", "-i", "--index-url",
    "--extra-index-url", "-t", "--target", "--prefix", "--root", "--platform",
    "--python-version", "--implementation", "--abi", "--no-binary", "--only-binary",
    "--config-settings", "-C", "--global-option", "--install-option", "--index",
    "--cache-dir", "--timeout", "--retries", "--trusted-host", "--proxy",
}
_SETUP_PY_BUILD_CMDS = {
    "sdist", "bdist_wheel", "bdist_egg", "develop", "egg_info", "install", "build", "build_py", "editable_wheel",
}


def _is_self_target(token: str) -> bool:
    t = token.strip().strip("\"'")
    if t in (".", "./", ".\\", "$PWD", "${PWD}", "${{ github.workspace }}", "$GITHUB_WORKSPACE"):
        return True
    return bool(_SELF_TARGET_RE.match(t))


def _is_python(prog: str) -> bool:
    return prog == "python" or re.fullmatch(r"python\d+(\.\d+)?", prog) is not None


def _is_pip(prog: str) -> bool:
    return prog in ("pip", "pip3") or re.fullmatch(r"pip\d+(\.\d+)?", prog) is not None


def _pip_self_install(args: list[str], prefix: str) -> Optional[str]:
    if not args or args[0] not in ("install", "wheel", "download"):
        return None
    sub = args[0]
    i = 1
    while i < len(args):
        a = args[i]
        if a in ("-e", "--editable"):
            if i + 1 < len(args) and _is_self_target(args[i + 1]):
                return f"{prefix} {sub} -e ."
            i += 2
            continue
        if a.startswith(("--editable=", "-e=")):
            if _is_self_target(a.split("=", 1)[1]):
                return f"{prefix} {sub} -e ."
            i += 1
            continue
        if a in _PIP_VALUE_OPTS:
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        if _is_self_target(a):
            return f"{prefix} {sub} ."
        i += 1
    return None


def scan_build_requirements(cmd: str, vcs_label: str) -> list[Requirement]:
    """Detect build/install commands that would read a git-derived version."""
    if not vcs_label:
        return []
    head = _strip_wrappers(cmd)
    toks = _tokens(head)
    if "|" in toks:
        toks = toks[: toks.index("|")]
    if not toks:
        return []
    prog = _basename(toks[0])
    rest = toks[1:]
    label: Optional[str] = None

    if _is_python(prog) and len(rest) >= 2 and rest[0] == "-m":
        mod = rest[1]
        tail = rest[2:]
        if mod == "build":
            label = "python -m build"
        elif mod == "pip":
            label = _pip_self_install(tail, "python -m pip")
        elif mod == "setuptools_scm":
            label = "python -m setuptools_scm"
        elif mod == "hatch" and tail[:1] == ["build"]:
            label = "python -m hatch build"
        elif mod == "pdm" and tail[:1] and tail[0] in ("build", "install", "lock"):
            label = f"python -m pdm {tail[0]}"
        elif mod == "poetry" and tail[:1] and tail[0] in ("build", "install", "lock"):
            label = f"python -m poetry {tail[0]}"
    elif _is_pip(prog):
        label = _pip_self_install(rest, prog)
    elif prog == "uv" and rest:
        sub = rest[0]
        if sub == "build":
            label = "uv build"
        elif sub in ("sync", "lock"):
            label = f"uv {sub}"
        elif sub == "pip" and len(rest) > 1 and rest[1] in ("install", "wheel", "download"):
            label = _pip_self_install(rest[1:], "uv pip")
    elif prog == "poetry" and rest[:1] and rest[0] in ("build", "install", "lock"):
        label = f"poetry {rest[0]}"
    elif prog == "hatch" and rest[:1] == ["build"]:
        label = "hatch build"
    elif prog == "pdm" and rest[:1] and rest[0] in ("build", "install", "lock"):
        label = f"pdm {rest[0]}"
    elif prog == "setuptools-scm":
        label = "setuptools-scm"
    elif _is_python(prog) and rest[:1] == ["setup.py"] and len(rest) > 1 and rest[1] in _SETUP_PY_BUILD_CMDS:
        label = f"python setup.py {rest[1]}"

    if not label:
        return []
    return [
        Requirement(
            "history",
            f"`{label}` derives the package version from git: {vcs_label}",
            needs_tags=True,
            source="build",
        )
    ]


# ---------------------------------------------------------------------------
# combined
# ---------------------------------------------------------------------------

def scan_command(cmd: str, vcs_label: str = "") -> ScanResult:
    """Classify one simple command (as returned by :func:`split_commands`)."""
    result = ScanResult()
    result.effects.extend(scan_effects(cmd))
    result.requirements.extend(scan_git_requirements(cmd))
    if not result.effects:
        result.requirements.extend(scan_build_requirements(cmd, vcs_label))
    return result
