# fetchdepth-check

**Find GitHub Actions steps that read git history behind a shallow `actions/checkout` — before they fail, or silently pass without doing their job.**

`fetchdepth-check` is an offline static checker. It needs no network, no GitHub token and no third-party Python packages: point it at a repository (or a single workflow file) and it reports every step whose git reads (`git describe`, `git merge-base`, `git diff base...HEAD`, `git rev-list --count`, `git tag`, `HEAD^2`, git-versioned builds, GoReleaser, Sonar, GitVersion, …) cannot be satisfied by the checkout that runs before it.

```
$ fetchdepth-check examples/broken
fetchdepth-check 0.1.0 — shallow-checkout audit for GitHub Actions
repo: examples/broken  |  git-derived version: setuptools-scm (pyproject.toml: [tool.setuptools_scm])

.github/workflows/release.yml
  [error] SHALLOW_HISTORY  line 22  job=release  step='Build sdist and wheel'
      job `release`, step 'Build sdist and wheel' (line 22): `python -m build` derives the package version from git: setuptools-scm (pyproject.toml: [tool.setuptools_scm]). But actions/checkout at line 15 uses the default fetch-depth: 1 and does not fetch tags: the build cannot see tags or commits before the shallow boundary, so the version silently falls back to a placeholder (for example setuptools-scm's 0.1.dev1) or the build fails outright.
      hint: Add `with: fetch-depth: 0` to the actions/checkout step that feeds this step (or run `git fetch --unshallow --tags` before it).
  ...
  [info] DYNAMIC_FETCH_DEPTH  line 58  job=matrix  step='Count commits'
      ...

5 errors, 0 warnings, 1 info across 1 workflow (5 jobs, 12 steps)
result: FAIL (fail-on: error)
```

## Why this exists

`actions/checkout` fetches **one commit and no tags** by default (`fetch-depth: 1`, `fetch-tags: false`). Every job that then reads history gets either a hard failure or — worse — a plausible-looking wrong answer. This is not a theoretical problem; these are real reports from 2026 alone (links checked 2026-12-31):

| Where | What went wrong |
| --- | --- |
| [anthropics/claude-cookbooks#813](https://github.com/anthropics/claude-cookbooks/pull/813) (2026-08) | Default `fetch-depth: 1`, then `git diff origin/$BASE_REF...HEAD \| grep ... \|\| echo ""`. The diff aborts, `\|\| echo ""` swallows it, the lint steps are skipped by an `if:` guard and the job reports success having run ruff zero times. |
| [millionco/react-doctor#1961](https://github.com/millionco/react-doctor/issues/1961) (2026-10, open) | The repo already used `fetch-depth: 0`, but the action's own `git fetch --depth=1 origin $BASE_SHA` turned the full clone shallow again; baseline mode then always degraded to the API fallback. |
| [zano-systems/objective-z#409](https://github.com/zano-systems/objective-z/issues/409) (2026-09) | A `changes` job gates four build jobs on a diff. A depth-1 fetch has no merge base, the diff fails, and the filter fails open: every job ran on every docs-only PR. |
| [pvliesdonk/fastmcp-server-template#536](https://github.com/pvliesdonk/fastmcp-server-template/issues/536) (2026-08) | `git merge-base` failed on a shallow checkout, so a reviewer fell back to `git diff origin/main..HEAD`, silently reviewing a 92-file range that was not the PR. |
| [render-engine/render-engine#1169](https://github.com/render-engine/render-engine/issues/1169) (2026-05) | Shallow checkouts made `setuptools_scm` report a junk version, breaking dependency resolution on every Dependabot PR. |
| [modular/modular#6656](https://github.com/modular/modular/issues/6656), [#6657](https://github.com/modular/modular/issues/6657) (2026-06) | Lint runs `git merge-base origin/main HEAD` in FAST mode; with `fetch-depth: 1` contributor PRs fail with `fatal: Not a valid object name origin/main`. |
| [sidbhatt11/ruby-workspace-manager#44](https://github.com/sidbhatt11/ruby-workspace-manager/issues/44) (2026-12) | The documented CI recipe fetches the base with `--depth=1`; there is no merge base on any pull request. |
| [dohrm/claude-rules#43](https://github.com/dohrm/claude-rules/issues/43) (2026-10) | A `fetch-depth: 0` checkout followed by `git fetch --depth=1 origin ${{ github.base_ref }}` cuts the base branch and breaks `origin/<base>...HEAD` once the base moves. |
| [devhusdk/rules_dx#22454](https://github.com/devhusdk/rules_dx/issues/22454) (2026-12) | Release notes treated *any* `git describe` failure (including "no names found" in a shallow clone) as "no previous release" and exited 0. |
| [pypa/setuptools_scm#480](https://github.com/pypa/setuptools_scm/issues/480) (2020, still the canonical thread) | "setuptools_scm incompatible with default actions/checkout": `fetch-depth: 0` is required, but slows big repos down — so people want to know *which* jobs actually need it. |

The tool documentation says the same thing in different words: the [actions/checkout README](https://github.com/actions/checkout#readme) defines `fetch-depth: 0` as "all history for all branches and tags" and `fetch-tags` as "Whether to fetch tags, even if fetch-depth > 0" (default `false`); the [GoReleaser action](https://github.com/goreleaser/goreleaser-action#readme) asks for `fetch-depth: 0`; the [SonarSource scan action](https://github.com/SonarSource/sonarqube-scan-action) example notes "Disabling shallow clones is recommended for improving the relevancy of reporting"; [GitVersion's docs](https://github.com/GitTools/actions) show `fetch-depth: 0`.

The gap: linters such as `actionlint` validate workflow syntax and expressions, and security scanners such as `zizmor` look for privilege and injection problems — but nothing tells you that *this* `git describe` or `git merge-base` sits behind a checkout that cannot possibly supply what it reads. People discover it in CI logs, or never discover it because the failure was swallowed.

## What it checks

`fetchdepth-check` walks every job of every workflow **in step order** and keeps a small state machine per job describing what git history the workspace has:

| Step | State after it |
| --- | --- |
| `actions/checkout` (no `with:`) | shallow, depth 1, no tags |
| `actions/checkout` + `fetch-depth: N` (N > 0) | shallow, depth N, tags only with `fetch-tags: true` |
| `actions/checkout` + `fetch-depth: 0` | full history and tags |
| `actions/checkout` + `repository: other/repo` | unchanged (another repository's checkout does not give this workspace history) |
| `fetch-depth` is `${{ … }}` or not a number | unknown (reported as `DYNAMIC_FETCH_DEPTH`, never guessed) |
| `git clone` / `git clone --depth N` | full / shallow depth N, no tags |
| `git fetch --unshallow` | full history (tags only if they were fetched or `--tags` is given) |
| `git fetch --depth=N` | shallow depth N again — even on a previously full clone |
| `git fetch --deepen=…` / `--shallow-since` / `--shallow-exclude` | still shallow, depth unknown |
| `git fetch --tags` | tags available, depth unchanged |

Each following step is then checked against that state.

**History / tag readers recognised in `run:` steps**

- `git describe` (needs history + tags), `git merge-base`, `git diff` with a base (`..`, `...`, `origin/…`, `@{…}`, variables), range or counted `git log` (`… | wc -l`, `grep -c`, `origin/main..HEAD`), `git rev-list` (unless `-1`/`--max-count`), `git shortlog`, `git blame` / `git annotate`
- `git tag` listings (`-l`, `--list`, `--sort`, `--contains`, `--verify`, piped output, or bare `git tag`) — as opposed to `git tag v1.2.3` / `git tag -a -m`, which *create* tags
- parent-commit references `HEAD^`, `HEAD^2`, `HEAD~N`, `@~N` with the exact minimum depth they need (`HEAD^2` → 2, `HEAD~4` → 5)
- build/install commands **only when the repository derives its version from git**: `python -m build`, `pip install .` / `-e .` (also `python -m pip`, `uv pip`, `pip3`), `uv build` / `uv sync` / `uv lock`, `poetry` / `hatch` / `pdm` build/install/lock, `python -m setuptools_scm`, `python setup.py sdist|bdist_wheel|…`. Detection (via `pyproject.toml`, `setup.py`, `setup.cfg`, `versioneer.py`) covers setuptools-scm, hatch-vcs, pdm-backend's scm, uv-dynamic-versioning and versioneer.

**Actions recognised by `uses:`** (only when they run on a shallow checkout)

| Action | Severity | Why |
| --- | --- | --- |
| `goreleaser/goreleaser-action` | error | README requires `fetch-depth: 0` |
| `cycjimmy/semantic-release-action`, `codfish/semantic-release-action` | error | computes versions and notes from tags and commits |
| `gittools/actions/gitversion/execute` | error | GitVersion docs require `fetch-depth: 0` |
| `paulhatch/semantic-version`, `anothrnick/github-tag-action` | error | tag-driven versioning |
| `SonarSource/sonarqube-scan-action`, `SonarSource/sonarcloud-github-action` | warning | shallow clones degrade blame/SCM reporting; the SonarSource examples recommend disabling them |

**What it deliberately does not flag:** bare `git log` / `git log --oneline` / `git log -1` piped to nothing (viewing the fetched slice is not a data read); `git tag` creation; `git commit`, `git add`, `git diff --name-only` without a base; `|| true` style best-effort steps are still checked, because the swallowing is exactly the failure mode; jobs and steps with `if: false` / `if: ${{ false }}` are skipped, as are reusable-workflow call jobs (`uses:` at job level).

## Rules

| Code | Default | Meaning |
| --- | --- | --- |
| `SHALLOW_HISTORY` | error | A step reads git history or tags that a shallow checkout does not have. |
| `SHALLOW_TAGS` | error | A step lists or reads git tags that the shallow checkout does not fetch. |
| `SHALLOW_DEPTH` | error | A step needs more commits of history than fetch-depth fetches (e.g. HEAD^, HEAD~N). |
| `NO_CHECKOUT` | error | A step needs git history but the job never checks out the repository before it. |
| `DYNAMIC_FETCH_DEPTH` | info | fetch-depth is an expression, so it cannot be verified statically. |
| `WORKFLOW_PARSE` | warning | The workflow uses YAML outside the supported subset and was not analysed. Reported as a warning instead of being skipped silently. |

`fetchdepth-check --explain SHALLOW_HISTORY` prints the long form of each rule; `--list-rules` lists them all.

## Install

Python 3.10+ and nothing else.

```bash
pip install .            # or: pipx install .
fetchdepth-check --version
```

From a source checkout without installing:

```bash
PYTHONPATH=src python -m fetchdepth_check --version
```

## Usage

```
fetchdepth-check [PATH ...] [--format text|json|github] [--fail-on error|warning|info|never]
                 [--strict] [--no-vcs-detect] [--list-rules] [--explain CODE] [--version]
```

| Option | Meaning |
| --- | --- |
| `PATH ...` | Repository directory, a directory of workflow files, or a single workflow file. Default: `.`. Directories are searched in `.github/workflows/` (or `.github/`, or the directory itself when it is named `workflows`). Multiple paths are combined and de-duplicated. |
| `--format text` | Human-readable report (default). |
| `--format json` | Machine-readable report: workflows, findings, summary counters, detected VCS tools, notes. |
| `--format github` | `::error` / `::warning` / `::notice` workflow commands, so findings show up as annotations on the PR/files view. |
| `--fail-on LEVEL` | Lowest severity that makes the run exit 1. Default `error`. `never` always exits 0. |
| `--strict` | Shorthand for `--fail-on warning`. |
| `--no-vcs-detect` | Do not treat build/install commands as git-version readers (only git commands and actions are checked). |
| `--list-rules` | Print the rules and exit 0 (`--format json` gives a JSON array). |
| `--explain CODE` | Explain one rule (case-insensitive) and exit 0. |

**Exit codes:** `0` — no finding at or above the fail-on level; `1` — at least one such finding; `2` — bad usage: path does not exist, unknown rule code, invalid option.

### Examples

```bash
fetchdepth-check                              # audit the repository in the current directory
fetchdepth-check path/to/repo --strict        # also fail on WORKFLOW_PARSE warnings
fetchdepth-check path/to/repo --format json   # feed a dashboard or another script
fetchdepth-check path/to/repo --format github # annotations inside a workflow run
fetchdepth-check path/to/repo/.github/workflows/release.yml   # audit one workflow file
fetchdepth-check --explain SHALLOW_TAGS                         # show the full explanation of a rule
```

Add it to CI — note that the audit job itself does not need history, and uses `--format github` for annotations:

```yaml
name: Audit workflows
on: [push, pull_request]
permissions:
  contents: read
jobs:
  fetchdepth:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5
      - uses: actions/setup-python@v6
        with:
          python-version: "3.12"
      - run: pip install .
      - run: fetchdepth-check . --format github --strict
```

### JSON output

```json
{
  "tool": "fetchdepth-check",
  "version": "0.1.0",
  "fail_on": "error",
  "repo": {
    "path": "examples/broken",
    "vcs_versioning": [
      {"tool": "setuptools-scm", "source": "pyproject.toml", "evidence": "[tool.setuptools_scm]"}
    ]
  },
  "workflows": [
    {
      "path": ".github/workflows/release.yml",
      "jobs_scanned": 5,
      "steps_scanned": 12,
      "findings": [
        {
          "code": "SHALLOW_HISTORY",
          "severity": "error",
          "workflow": ".github/workflows/release.yml",
          "line": 22,
          "job": "release",
          "step": "Build sdist and wheel",
          "message": "…",
          "hint": "…"
        }
      ]
    }
  ],
  "summary": {"errors": 5, "warnings": 0, "infos": 1, "workflows": 1, "jobs": 5, "steps": 12, "failed": true},
  "notes": []
}
```

## Examples

- [`examples/clean`](examples/clean) — a `setuptools-scm` project whose release workflow checks out with `fetch-depth: 0` before building and runs `git checkout HEAD^2` with `fetch-depth: 2`. Result: 0 findings, exit 0, also under `--strict`.
- [`examples/broken`](examples/broken) — the same project with the mistakes real workflows make: default-depth build with `setuptools-scm`, `git describe` at depth 1, `git diff origin/${{ github.base_ref }}...HEAD | grep ... '\|\| echo ""'` after a depth-1 checkout, `git checkout HEAD^2` at depth 1, `git tag --sort=-v:refname | tail -n 1` at depth 1, and a matrix-driven `fetch-depth: ${{ matrix.depth }}` before a commit count. Result: 5 errors + 1 info, exit 1.

## How it is verified

Two independent layers, both runnable offline:

1. **215 unit tests** (`unittest`, no dependencies) drive the YAML-subset parser, the command classifier, the state machine, the VCS detection, all output formats and exit codes, backed by five fixture repositories in `tests/fixtures/` with exact assertions on codes, severities, job names and line numbers:

   ```bash
   PYTHONPATH=src python -m unittest discover -s tests -t . -v
   ```

2. **`tools/crosscheck_git.py` checks the checker against real git.** It builds a throwaway repository (7 commits, a side branch, a merge commit at HEAD, two lightweight tags and one annotated tag), recreates each scenario with real `git clone --depth` / `git fetch` commands (the way `actions/checkout` fetches: `--no-tags --depth N --single-branch`, `fetch --tags --depth=1`, `fetch --unshallow --tags`, a later `fetch --depth=1` on a full clone, two branch tips fetched one commit deep), runs the checker on the equivalent synthetic workflow, and compares both against a full clone. A case is consistent when *the checker predicts a finding ⇔ the shallow workspace behaves differently from the full clone* (fails, or prints a different answer), and *predicts nothing ⇔ exit code and output are identical*. 29 cases, all consistent on git 2.55:

   ```bash
   python tools/crosscheck_git.py
   ```

   Some observed results worth knowing: `git merge-base` in a two-branch shallow clone exits 1 with **no output at all**; `git describe` fails with `No names found` (without tags) or `No tags can describe` (with tags but shallow); `git checkout HEAD^2` fails with `pathspec 'HEAD^2' did not match any file(s) known to git`; `git fetch --depth=1 --tags` makes `git tag -l` list every tag while `git describe` still cannot use them — which is why the tool reports `SHALLOW_TAGS` and `SHALLOW_HISTORY` separately.

`tools/crosscheck_git.py` exits 0 with a `SKIP` notice when git is not installed.

## Limitations

- **Static, lexical shell analysis.** Commands inside `run:` are split on newlines, `;`, `&&`, `||`, `&` and pipelines are kept together for classification. Shell functions, loops, variables holding commands, `eval`, composite actions in the same repository and reusable workflows called via `uses:` are not interpreted; a reusable-workflow job is skipped entirely.
- **Only `fetch-depth` values matter.** `fetch-tags` is treated as true only for `true/yes/on/1`. Other checkout inputs (`sparse-checkout`, `filter`, `submodules`) are ignored.
- **Dynamic values are info, not errors.** `fetch-depth: ${{ … }}` and non-numeric values produce `DYNAMIC_FETCH_DEPTH` findings (info) and suppress error-level guesses.
- **YAML subset.** The bundled parser supports block mappings/sequences, plain/single/double-quoted scalars, literal/folded block scalars, single-line flow collections and comments. Anchors/aliases (`&`/`*`), tags, multi-line quoted scalars and tab indentation are rejected and reported as `WORKFLOW_PARSE` warnings rather than guessed at; use `--strict` to make them fail.
- **Git-versioned builds are Python-only.** Other ecosystems' build tools are not modelled as history readers (the actions table still applies).
- **A depth of N is treated as N generations.** With merge commits `git fetch --depth: N` can keep more than N commits, so `SHALLOW_DEPTH` uses the documented minimum: `HEAD^` and `HEAD^2` need 2, `HEAD~N` needs `N + 1`.
- **Not covered:** whether the job's checkout `ref:` matches the branch the git commands expect (e.g. `origin/main` existing at all), submodules, and anything that reads history over the network instead of from the workspace. The `NO_CHECKOUT` check covers only "no checkout at all in this job before the step".

## Project layout

```
src/fetchdepth_check/
  yaml_lite.py     YAML-subset parser with line numbers (no PyYAML)
  workflows.py     workflow/job/step model, file discovery
  commands.py      lexical classification of shell commands (effects + requirements)
  actions.py       table of history-reading actions
  repo_meta.py     detection of git-derived versioning in Python projects
  engine.py        per-job checkout state machine and finding generation
  rules.py         rule registry (codes, severities, explanations)
  report.py        text / JSON / GitHub-annotation renderers
  cli.py           argument parsing, exit codes
tests/             unittest suite + fixtures
examples/          runnable clean and broken examples
tools/             crosscheck_git.py (real-git oracle)
```

## License

[MIT](LICENSE)
