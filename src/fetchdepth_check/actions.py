"""Known GitHub Actions that read git history or tags from the checked-out repo.

Each entry records why the action needs the full history and where that
requirement is documented.  Matching is by ``owner/repo`` or ``owner/repo/path``
prefix (case-insensitive, ``@ref`` ignored).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class ActionRule:
    action: str      # lower-case "owner/repo" or "owner/repo/path"
    severity: str    # "error" = action cannot work as intended; "warning" = degraded output
    what: str        # what the action reads from git
    evidence: str    # documentation URL backing the requirement


ACTIONS: tuple[ActionRule, ...] = (
    ActionRule(
        action="goreleaser/goreleaser-action",
        severity="error",
        what="GoReleaser builds the version, changelog and tag from the full git history and tags",
        evidence="https://github.com/goreleaser/goreleaser-action#usage",
    ),
    ActionRule(
        action="cycjimmy/semantic-release-action",
        severity="error",
        what="semantic-release derives the next version and the changelog from git tags and commit history",
        evidence="https://github.com/cycjimmy/semantic-release-action#checkout",
    ),
    ActionRule(
        action="codfish/semantic-release-action",
        severity="error",
        what="semantic-release derives the next version and the changelog from git tags and commit history",
        evidence="https://github.com/codfish/semantic-release-action#usage",
    ),
    ActionRule(
        action="gittools/actions/gitversion/execute",
        severity="error",
        what="GitVersion calculates the version from the full commit graph and tags",
        evidence="https://gitversion.net/docs/reference/build-servers/github-actions",
    ),
    ActionRule(
        action="paulhatch/semantic-version",
        severity="error",
        what="semantic-version walks git history and tags to compute the version",
        evidence="https://github.com/PaulHatch/semantic-version#usage",
    ),
    ActionRule(
        action="anothrnick/github-tag-action",
        severity="error",
        what="github-tag-action reads git tags and history to compute the next tag",
        evidence="https://github.com/anothrNick/github-tag-action#usage",
    ),
    ActionRule(
        action="sonarsource/sonarqube-scan-action",
        severity="warning",
        what="SonarQube analysis uses git blame for issue attribution; SonarSource recommends disabling shallow clones",
        evidence="https://github.com/SonarSource/sonarqube-scan-action#quick-start",
    ),
    ActionRule(
        action="sonarsource/sonarcloud-github-action",
        severity="warning",
        what="SonarCloud analysis uses git blame for issue attribution; SonarSource recommends disabling shallow clones",
        evidence="https://github.com/SonarSource/sonarcloud-github-action",
    ),
)


def action_name(uses: str) -> str:
    """Normalise a step ``uses:`` value: strip ``@ref`` and whitespace."""
    name = (uses or "").strip()
    if "@" in name:
        name = name.split("@", 1)[0]
    return name.strip().lower()


def classify_action(uses: str) -> Optional[ActionRule]:
    """Return the matching rule for a step's ``uses:`` value, if any."""
    name = action_name(uses)
    if not name or name.startswith((".", "docker://")):
        return None
    for rule in ACTIONS:
        if name == rule.action or name.startswith(rule.action + "/"):
            return rule
    return None
