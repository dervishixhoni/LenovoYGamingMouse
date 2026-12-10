#!/usr/bin/env python3
"""
Periodic dependency & security maintenance for a Go project.

Scans go.mod's modules and the Go toolchain's standard library with govulncheck, discovers
updates for Go modules (tagged releases, or the default branch for modules tracked that way),
the Go toolchain, SHA-pinned GitHub Actions and the CI container images, verifies them with
scripts/check.sh (core packages and the GTK app), and ships every passing update in a single
`chore/dependency-updates` PR. The PR is merged automatically once the CI workflow passes on
it; the merge then publishes the next patch release. Updates that fail verification and
vulnerabilities that no update fixes are tracked in labeled issues, which are closed again once
resolved. An incomplete scan is reported as needing attention instead of as a clean result.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Iterable

# Project-specific settings
PROJECT_NAME = "LenovoYGamingMouse"
CI_WORKFLOW_FILE = "release.yml"
CI_WORKFLOW_NAME = "release"
# Packages that build without cgo; scanned on their own when the GTK headers are missing.
SYMBOL_SCAN_PACKAGES = ["./internal/...", "./cmd/lymouse"]
# Commands that must pass for an update to be accepted.
CHECK_STEPS = [
    ("Core checks (`scripts/check.sh`)", ["scripts/check.sh"]),
    ("GTK app checks (`scripts/check.sh gtk`)", ["scripts/check.sh", "gtk"]),
]
# Modules without usable release tags, tracked at a branch. Each dict is updated as one unit.
BRANCH_TRACKED_MODULES: list[dict[str, str]] = [
    {
        "github.com/diamondburned/gotk4/pkg": "4",
        "github.com/diamondburned/gotk4-adwaita/pkg": "adw",
    },
]
GIT_USER_NAME = "dervishixhoni"
GIT_USER_EMAIL = "139445849+dervishixhoni@users.noreply.github.com"

UPDATE_BRANCH = "chore/dependency-updates"
SECURITY_ISSUE_MARKER = f"<!-- {PROJECT_NAME.lower()}-security-scan -->"
HELD_ISSUE_MARKER = f"<!-- {PROJECT_NAME.lower()}-held-updates -->"
USER_AGENT = f"{PROJECT_NAME}-Maintainer/1.0"
MAX_ISOLATIONS = 25

PRERELEASE_RE = re.compile(
    r"(?:^|[-._])(alpha|beta|rc|cr|dev|snapshot|preview|eap|nightly|m\d+)(?:[-._\d]|$)",
    re.IGNORECASE,
)
# `uses: owner/repo[/path]@v4` or SHA-pinned `uses: owner/repo[/path]@<40-hex> # v4.2.2`
ACTION_USES_RE = re.compile(
    r'^(\s*(?:-\s*)?uses:\s*)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)((?:/[A-Za-z0-9_./-]+)?)'
    r'@([0-9a-f]{40}|v?\d+(?:\.\d+)*)(\s*#\s*(v?\d+(?:\.\d+)*))?(\s*(?:#.*)?)$'
)
SHA_RE = re.compile(r"^[0-9a-f]{40}$")


@dataclasses.dataclass
class UpdateCandidate:
    key: str
    kind: str  # "go-module", "go-toolchain", "github-action" or "container"
    display_name: str
    current_version: str
    new_version: str
    bump_type: str  # "patch", "minor", "major", "branch" or "image"
    is_security: bool = False
    advisories: list[dict] = dataclasses.field(default_factory=list)
    target_files: list[str] = dataclasses.field(default_factory=list)
    # Smallest release that fixes every advisory; tried when `new_version` fails verification.
    fixed_version: str | None = None
    # Commit SHA for `new_version` when the action is SHA-pinned in workflow files.
    new_sha: str | None = None
    # `module@version` arguments for `go get`.
    coords: list[str] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class BuildTestResult:
    passed: bool
    failed_step: str = ""
    error_excerpt: str = ""


@dataclasses.dataclass
class HeldUpdate:
    candidate: UpdateCandidate
    reason: str
    details: str = ""


def is_prerelease(version: str) -> bool:
    return bool(PRERELEASE_RE.search(version))


def parse_semver_nums(version: str) -> tuple[int, ...]:
    core = version.lstrip("vV")
    core = re.split(r"[-+]", core, maxsplit=1)[0]
    parts = [int(p) for p in re.findall(r"\d+", core)]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def version_gt(candidate: str, current: str) -> bool:
    c_nums = parse_semver_nums(candidate)
    cur_nums = parse_semver_nums(current)
    if c_nums != cur_nums:
        return c_nums > cur_nums
    # Stable beats pre-release of the same core version
    return is_prerelease(current) and not is_prerelease(candidate)


def classify_bump(current: str, candidate: str) -> str:
    cur = parse_semver_nums(current)
    cand = parse_semver_nums(candidate)
    if cand[0] != cur[0]:
        return "major"
    if cand[1] != cur[1]:
        return "minor"
    return "patch"


def http_get_text(url: str, headers: dict[str, str] | None = None, timeout: int = 15) -> str | None:
    req = urllib.request.Request(url, headers=headers or {"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError):
        return None


def resolve_action_sha(repo: str, tag: str, headers: dict[str, str]) -> str | None:
    txt = http_get_text(f"https://api.github.com/repos/{repo}/commits/{tag}", headers=headers)
    if not txt:
        return None
    try:
        sha = json.loads(txt).get("sha")
    except json.JSONDecodeError:
        return None
    return sha if sha and SHA_RE.match(sha) else None


def scan_github_actions(workflow_dir: Path, github_token: str | None) -> list[UpdateCandidate]:
    if not workflow_dir.exists():
        return []
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"

    # (repo, current version, sha-pinned?) -> workflow files
    action_refs: dict[tuple[str, str, bool], list[str]] = {}
    for wf in sorted(workflow_dir.glob("*.y*ml")):
        for line in wf.read_text(encoding="utf-8").splitlines():
            m = ACTION_USES_RE.match(line)
            if not m:
                continue
            repo, ref, pinned_version = m.group(2), m.group(4), m.group(6)
            if SHA_RE.match(ref):
                if not pinned_version:
                    continue  # SHA without a version comment: nothing to compare against
                key = (repo, pinned_version, True)
            else:
                key = (repo, ref, False)
            action_refs.setdefault(key, [])
            rel = str(wf)
            if rel not in action_refs[key]:
                action_refs[key].append(rel)

    latest_cache: dict[str, str | None] = {}
    candidates: list[UpdateCandidate] = []
    for (repo, current_tag, sha_pinned), files in sorted(action_refs.items()):
        if repo not in latest_cache:
            latest_tag: str | None = None
            rel_json = http_get_text(f"https://api.github.com/repos/{repo}/releases/latest", headers=headers)
            if rel_json:
                try:
                    latest_tag = json.loads(rel_json).get("tag_name")
                except json.JSONDecodeError:
                    latest_tag = None
            if not latest_tag:
                tags_json = http_get_text(f"https://api.github.com/repos/{repo}/tags?per_page=15", headers=headers)
                if tags_json:
                    try:
                        tags = [t.get("name", "") for t in json.loads(tags_json) if t.get("name")]
                        stable_tags = [t for t in tags if re.match(r"^v?\d+(?:\.\d+)*$", t)]
                        if stable_tags:
                            latest_tag = max(stable_tags, key=parse_semver_nums)
                    except json.JSONDecodeError:
                        latest_tag = None
            latest_cache[repo] = latest_tag

        latest = latest_cache[repo]
        if not latest:
            continue

        current_parts = current_tag.lstrip("vV").split(".")
        latest_nums = parse_semver_nums(latest)
        current_nums = parse_semver_nums(current_tag)
        key = f"action-{repo.replace('/', '-')}-{current_tag}"

        if sha_pinned:
            if not version_gt(latest, current_tag):
                continue
            new_sha = resolve_action_sha(repo, latest, headers)
            if not new_sha:
                continue
            candidates.append(
                UpdateCandidate(
                    key=key,
                    kind="github-action",
                    display_name=repo,
                    current_version=current_tag,
                    new_version=latest,
                    bump_type=classify_bump(current_tag, latest),
                    target_files=files,
                    new_sha=new_sha,
                )
            )
        # If pinned to major tag (e.g. @v4), only propose when major increases (e.g. @v5)
        elif len(current_parts) == 1:
            if latest_nums[0] > current_nums[0]:
                prefix = "v" if current_tag.startswith(("v", "V")) else ""
                proposed = f"{prefix}{latest_nums[0]}"
                candidates.append(
                    UpdateCandidate(
                        key=key,
                        kind="github-action",
                        display_name=repo,
                        current_version=current_tag,
                        new_version=proposed,
                        bump_type="major",
                        target_files=files,
                    )
                )
        elif version_gt(latest, current_tag):
            candidates.append(
                UpdateCandidate(
                    key=key,
                    kind="github-action",
                    display_name=repo,
                    current_version=current_tag,
                    new_version=latest,
                    bump_type=classify_bump(current_tag, latest),
                    target_files=files,
                )
            )
    return candidates


def apply_action_updates(updates: list[UpdateCandidate]) -> bool:
    action_updates = [u for u in updates if u.kind == "github-action"]
    if not action_updates:
        return False
    changed = False
    by_repo_cur = {(u.display_name, u.current_version): u for u in action_updates}
    files = sorted({f for u in action_updates for f in u.target_files})
    for file_str in files:
        path = Path(file_str)
        if not path.exists():
            continue
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        out: list[str] = []
        file_changed = False
        for line in lines:
            newline = "\n" if line.endswith("\n") else ""
            raw = line.rstrip("\r\n")
            m = ACTION_USES_RE.match(raw)
            if m:
                sha_pinned = bool(SHA_RE.match(m.group(4)))
                current = m.group(6) if sha_pinned else m.group(4)
                update = by_repo_cur.get((m.group(2), current))
                if update and (not sha_pinned or update.new_sha):
                    prefix = f"{m.group(1)}{m.group(2)}{m.group(3)}"
                    if sha_pinned:
                        out.append(f"{prefix}@{update.new_sha} # {update.new_version}{m.group(7)}{newline}")
                    else:
                        out.append(f"{prefix}@{update.new_version}{m.group(7)}{newline}")
                    file_changed = True
                    changed = True
                    continue
            out.append(line)
        if file_changed:
            path.write_text("".join(out), encoding="utf-8")
    return changed


def run_cmd(cmd: list[str], check: bool = True, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, text=True, capture_output=True, check=check, env={**os.environ, **env} if env else None)


def extract_error_excerpt(output: str, max_lines: int = 45) -> str:
    lines = [ln for ln in output.splitlines() if ln.strip()]
    tail = lines[-max_lines:] if len(lines) > max_lines else lines
    return "\n".join(tail)


def ensure_label(name: str, color: str, description: str) -> None:
    run_cmd(["gh", "label", "create", name, "--color", color, "--description", description, "--force"], check=False)


def get_open_pr_number(branch: str) -> int | None:
    proc = run_cmd(["gh", "pr", "list", "--head", branch, "--state", "open", "--json", "number"], check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        items = json.loads(proc.stdout)
        return items[0]["number"] if items else None
    except (json.JSONDecodeError, IndexError, KeyError):
        return None


def upsert_pr(
    branch: str,
    base_branch: str,
    title: str,
    body: str,
    labels: list[str],
    token: str | None = None,
) -> tuple[int | None, bool]:
    """
    Pushes `branch` and opens (or updates) its PR. A new PR is opened with `token` when given.
    Returns the PR number and whether the PR was opened with `token` in this call.
    """
    run_cmd(["git", "push", "--force", "origin", branch], check=True)
    pr_num = get_open_pr_number(branch)
    if pr_num is None:
        cmd = ["gh", "pr", "create", "--base", base_branch, "--head", branch, "--title", title, "--body", body]
        for lbl in labels:
            cmd.extend(["--label", lbl])
        env = {"GH_TOKEN": token, "GITHUB_TOKEN": token} if token else None
        proc = run_cmd(cmd, check=True, env=env)
        m = re.search(r"/pull/(\d+)", proc.stdout)
        return (int(m.group(1)) if m else get_open_pr_number(branch)), bool(token)
    cmd = ["gh", "pr", "edit", str(pr_num), "--title", title, "--body", body]
    for lbl in labels:
        cmd.extend(["--add-label", lbl])
    run_cmd(cmd, check=False)
    return pr_num, False


def rate_limit_wait_s(stderr: str) -> int | None:
    """
    Seconds to sleep when a `gh` call failed on GitHub's API rate limit (None for other errors):
    until the limit resets (the rate_limit endpoint itself is not counted), at least a minute.
    """
    if "rate limit" not in stderr.lower():
        return None
    proc = run_cmd(["gh", "api", "rate_limit", "-q", ".resources.core.reset"], check=False)
    try:
        reset = int(proc.stdout.strip())
    except ValueError:
        return 300
    return max(reset - int(time.time()), 0) + 60


def wait_for_ci(
    branch: str,
    head_sha: str,
    event: str = "workflow_dispatch",
    timeout_s: int = 60 * 60,
    poll_s: int = 60,
) -> tuple[bool, str]:
    """
    Waits for the CI workflow's `event` run on `head_sha`, dispatching it first for `workflow_dispatch`.

    The update PR is opened with MAINTENANCE_TOKEN, so CI runs on `pull_request` like any PR. A PR
    opened with the workflow's GITHUB_TOKEN would get `pull_request` runs held for approval instead.
    """
    if event == "workflow_dispatch":
        dispatch = run_cmd(["gh", "workflow", "run", CI_WORKFLOW_FILE, "--ref", branch], check=False)
        if dispatch.returncode != 0:
            return False, f"could not dispatch `{CI_WORKFLOW_FILE}`: {dispatch.stderr.strip()}"

    deadline = time.monotonic() + timeout_s
    run_id: int | None = None
    while time.monotonic() < deadline:
        proc = run_cmd(
            [
                "gh", "run", "list", "--workflow", CI_WORKFLOW_FILE, "--branch", branch,
                "--event", event, "--limit", "10",
                "--json", "databaseId,headSha,status,conclusion,url",
            ],
            check=False,
        )
        if proc.returncode != 0:
            # The API budget is shared with everything else using the same account; wait it out
            # instead of failing the run.
            wait_s = rate_limit_wait_s(proc.stderr or "")
            if wait_s is not None:
                time.sleep(min(wait_s, max(deadline - time.monotonic(), 0)))
                continue
        try:
            runs = json.loads(proc.stdout) if proc.returncode == 0 and proc.stdout.strip() else []
        except json.JSONDecodeError:
            runs = []
        for r in runs:
            if r.get("headSha") != head_sha:
                continue
            if run_id is None or r.get("databaseId") == run_id:
                run_id = r.get("databaseId")
                if r.get("status") == "completed":
                    return r.get("conclusion") == "success", r.get("url", "")
                break
        time.sleep(poll_s)
    return False, f"timed out waiting for `{CI_WORKFLOW_FILE}` on {head_sha[:7]}"


def wait_for_cache_warming(timeout_s: int = 60 * 60, poll_s: int = 30) -> None:
    """
    Waits for this run's WARM_JOBS (space-separated job names). They compile the `--plan` update
    and save the CI caches for it under main, so the update PR's checks restore them instead of
    compiling from scratch. Their result does not matter: CI checks the PR either way.
    """
    names = set(os.environ.get("WARM_JOBS", "").split())
    run_id = os.environ.get("GITHUB_RUN_ID")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not names or not run_id or not repo:
        return
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        proc = run_cmd(
            ["gh", "api", f"repos/{repo}/actions/runs/{run_id}/jobs", "--jq", '.jobs[] | [.name, .status] | @tsv'],
            check=False,
        )
        done = {line.split("\t")[0] for line in proc.stdout.splitlines() if line.endswith("\tcompleted")}
        if proc.returncode == 0 and names <= done:
            return
        time.sleep(poll_s)


def fast_forward_main(base_branch: str, base_sha: str, head_sha: str) -> tuple[bool, str]:
    """
    Merges the CI-checked update commit by pushing it to `base_branch` as a fast-forward, so the
    commit on main keeps GIT_USER_NAME as author and committer (a merge made by GitHub would be
    stamped with the merging account's profile name). Refuses when `base_branch` has moved since
    the update was built or when `head_sha` is not built directly on it; GitHub then marks the PR
    as merged by itself.
    """
    run_cmd(["git", "fetch", "origin", base_branch], check=False)
    remote = run_cmd(["git", "rev-parse", f"origin/{base_branch}"], check=False).stdout.strip()
    if remote != base_sha:
        return False, f"`{base_branch}` moved from {base_sha[:7]} to {remote[:7] or 'unknown'} since the update was built"
    parent = run_cmd(["git", "rev-parse", f"{head_sha}^"], check=False).stdout.strip()
    if parent != base_sha:
        return False, f"{head_sha[:7]} is not built directly on {base_sha[:7]}"
    proc = run_cmd(["git", "push", "origin", f"{head_sha}:refs/heads/{base_branch}"], check=False)
    if proc.returncode != 0:
        return False, proc.stderr.strip()
    return True, ""


def upsert_tracking_issue(marker: str, title: str, body: str | None, labels: list[str]) -> bool:
    """
    Keeps one open issue (identified by `marker` in its body) in sync with `body`.
    A `None` body closes the issue because the problem it tracked is resolved.
    Returns False if GitHub could not be queried.
    """
    proc = run_cmd(
        ["gh", "issue", "list", "--state", "open", "--label", labels[0], "--limit", "100", "--json", "number,body"],
        check=False,
    )
    if proc.returncode != 0:
        return False
    try:
        issues = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        return False
    existing = next((i["number"] for i in issues if marker in (i.get("body") or "")), None)

    if body is None:
        if existing is not None:
            run_cmd(["gh", "issue", "close", str(existing), "--comment", "Resolved by the latest dependency scan."], check=False)
        return True

    full_body = f"{marker}\n{body}"
    if existing is None:
        cmd = ["gh", "issue", "create", "--title", title, "--body", full_body]
        for lbl in labels:
            cmd.extend(["--label", lbl])
    else:
        cmd = ["gh", "issue", "edit", str(existing), "--title", title, "--body", full_body]
    return run_cmd(cmd, check=False).returncode == 0


def format_advisories(advisories: list[dict]) -> str:
    return ", ".join(f"[{a['cves'][0] if a.get('cves') else a['id']}]({a['url']})" for a in advisories)


def compute_next_patch_tag(tags: Iterable[str]) -> str:
    """
    Finds the highest x.y.z tag (optional leading 'v') and increments z by 1
    with no upper limit. Defaults to 'v1.0.0' if no x.y.z tags exist.
    """
    parsed: list[tuple[int, int, int, str]] = []
    for raw in tags:
        t = raw.strip()
        m = re.match(r"^(v?)(\d+)\.(\d+)\.(\d+)$", t)
        if m:
            parsed.append((int(m.group(2)), int(m.group(3)), int(m.group(4)), m.group(1)))
    if not parsed:
        return "v1.0.0"
    major, minor, patch, prefix = max(parsed, key=lambda item: (item[0], item[1], item[2]))
    return f"{prefix}{major}.{minor}.{patch + 1}"


def get_next_patch_tag_from_git() -> str:
    run_cmd(["git", "fetch", "--tags", "--force"], check=False)
    proc = run_cmd(["git", "tag", "--list"], check=False)
    tags = proc.stdout.splitlines() if proc.returncode == 0 else []
    return compute_next_patch_tag(tags)


def write_github_outputs(values: dict[str, str]) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT")
    if not out_path:
        return
    with open(out_path, "a", encoding="utf-8") as fh:
        for k, v in values.items():
            fh.write(f"{k}={v}\n")


def write_summary(text: str) -> None:
    print(text)
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        Path(summary_file).write_text(text, encoding="utf-8")


# ---------------------------------------------------------------------------
# Go modules, toolchain and container images
# ---------------------------------------------------------------------------


def go_semver_key(version: str) -> tuple:
    """Semantic-version precedence key for Go module versions, including pseudo-versions."""
    v = version.lstrip("vV").split("+", 1)[0]
    core, _, pre = v.partition("-")
    nums = [int(p) if p.isdigit() else 0 for p in core.split(".")]
    while len(nums) < 3:
        nums.append(0)
    if not pre:
        return (*nums[:3], 1, ())
    idents = []
    for ident in pre.split("."):
        idents.append((0, int(ident), "") if ident.isdigit() else (1, 0, ident))
    return (*nums[:3], 0, tuple(idents))


def go_version_gt(candidate: str, current: str) -> bool:
    return go_semver_key(candidate) > go_semver_key(current)


def go_json_stream(text: str) -> list[dict]:
    """Decodes the concatenated JSON objects printed by `go list -json` and govulncheck."""
    decoder = json.JSONDecoder()
    out: list[dict] = []
    idx = 0
    text = text.strip()
    while idx < len(text):
        obj, end = decoder.raw_decode(text, idx)
        out.append(obj)
        idx = end
        while idx < len(text) and text[idx].isspace():
            idx += 1
    return out


def read_go_mod() -> dict:
    proc = run_cmd(["go", "mod", "edit", "-json"], check=True)
    return json.loads(proc.stdout)


def scan_go_modules() -> tuple[list[UpdateCandidate], list[str]]:
    """Proposes updates for every module required in go.mod. Returns candidates and problems."""
    problems: list[str] = []
    mod = read_go_mod()
    required = {r["Path"]: r["Version"] for r in mod.get("Require") or []}
    tracked = {m for group in BRANCH_TRACKED_MODULES for m in group}
    candidates: list[UpdateCandidate] = []

    tagged = sorted(p for p in required if p not in tracked)
    if tagged:
        proc = run_cmd(["go", "list", "-m", "-u", "-json", *tagged], check=False)
        if proc.returncode != 0:
            problems.append(f"`go list -m -u` failed: {extract_error_excerpt(proc.stderr, 10)}")
        else:
            for info in go_json_stream(proc.stdout):
                update = (info.get("Update") or {}).get("Version")
                current = info.get("Version", "")
                if update and go_version_gt(update, current):
                    candidates.append(
                        UpdateCandidate(
                            key=f"go-{info['Path']}",
                            kind="go-module",
                            display_name=info["Path"],
                            current_version=current,
                            new_version=update,
                            bump_type=classify_bump(current, update),
                            target_files=["go.mod", "go.sum"],
                            coords=[f"{info['Path']}@{update}"],
                        )
                    )

    # Modules without recent tags are tracked at their default branch, one group at a time so
    # bindings that must match (gotk4 and gotk4-adwaita) are always updated together.
    for group in BRANCH_TRACKED_MODULES:
        present = [m for m in group if m in required]
        if not present:
            continue
        heads: dict[str, str] = {}
        for module in present:
            query = f"{module}@{group[module]}"
            proc = run_cmd(["go", "list", "-m", "-json", query], check=False)
            if proc.returncode != 0:
                problems.append(f"Could not resolve `{query}`: {extract_error_excerpt(proc.stderr, 5)}")
                continue
            head = json.loads(proc.stdout).get("Version", "")
            # Never move backwards (for example to an older tag than the pinned pseudo-version).
            if head and go_version_gt(head, required[module]):
                heads[module] = head
        if heads:
            candidates.append(
                UpdateCandidate(
                    key="go-group-" + "+".join(present),
                    kind="go-module",
                    display_name=" + ".join(present),
                    current_version=", ".join(required[m] for m in heads),
                    new_version=", ".join(heads[m] for m in heads),
                    bump_type="branch",
                    target_files=["go.mod", "go.sum"],
                    coords=[f"{m}@{v}" for m, v in heads.items()],
                )
            )
    return candidates, problems


def latest_stable_go() -> str | None:
    txt = http_get_text("https://go.dev/dl/?mode=json")
    if not txt:
        return None
    try:
        releases = json.loads(txt)
    except json.JSONDecodeError:
        return None
    for rel in releases:
        if rel.get("stable") and re.match(r"^go\d+\.\d+\.\d+$", rel.get("version", "")):
            return rel["version"]
    return None


def scan_go_toolchain() -> tuple[UpdateCandidate | None, str | None]:
    mod = read_go_mod()
    current = mod.get("Toolchain") or ("go" + (mod.get("Go") or ""))
    latest = latest_stable_go()
    if not latest:
        return None, "Could not read the latest Go release from go.dev."
    if not go_version_gt(latest.removeprefix("go"), current.removeprefix("go")):
        return None, None
    return (
        UpdateCandidate(
            key="go-toolchain",
            kind="go-toolchain",
            display_name="Go toolchain",
            current_version=current,
            new_version=latest,
            bump_type=classify_bump(current.removeprefix("go"), latest.removeprefix("go")),
            target_files=["go.mod"],
        ),
        None,
    )


def go_get(specs: list[str]) -> subprocess.CompletedProcess[str]:
    return run_cmd(["go", "get", *specs], check=False)


def apply_go_updates(updates: list[UpdateCandidate]) -> bool:
    changed = False
    toolchain = next((u for u in updates if u.kind == "go-toolchain"), None)
    if toolchain:
        run_cmd(["go", "mod", "edit", f"-toolchain={toolchain.new_version}"], check=True)
        changed = True
    specs = [c for u in updates if u.kind == "go-module" for c in u.coords]
    if specs:
        proc = go_get(specs)
        if proc.returncode != 0:
            raise RuntimeError(f"go get {' '.join(specs)} failed:\n{proc.stderr}")
        changed = True
    if changed:
        proc = run_cmd(["go", "mod", "tidy"], check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"go mod tidy failed:\n{proc.stderr}")
    return changed


CONTAINER_RE = re.compile(r"^(\s*container:\s*)(fedora|archlinux):([A-Za-z0-9._-]+)(\s*(?:#.*)?)$")


def docker_hub_tags(image: str) -> list[dict]:
    txt = http_get_text(
        f"https://hub.docker.com/v2/repositories/library/{image}/tags?page_size=100&ordering=last_updated"
    )
    if not txt:
        return []
    try:
        return json.loads(txt).get("results") or []
    except json.JSONDecodeError:
        return []


def latest_container_tag(image: str, current: str) -> str | None:
    tags = docker_hub_tags(image)
    if image == "fedora":
        # The numbered release that `latest` points at (never rawhide or a branched pre-release).
        latest_digest = next((t.get("digest") for t in tags if t.get("name") == "latest"), None)
        numbered = [t["name"] for t in tags if t.get("name", "").isdigit() and t.get("digest") == latest_digest]
        best = max(numbered, key=int, default=None)
        return best if best and current.isdigit() and int(best) > int(current) else None
    if image == "archlinux":
        m = re.match(r"^(base(?:-devel)?)-(\d{8})\.0\.(\d+)$", current)
        if not m:
            return None
        flavour = m.group(1)
        dated = [
            t["name"] for t in tags
            if re.match(rf"^{flavour}-\d{{8}}\.0\.\d+$", t.get("name", ""))
        ]
        best = max(dated, key=lambda n: tuple(int(x) for x in re.findall(r"\d+", n)), default=None)
        if best and tuple(int(x) for x in re.findall(r"\d+", best)) > tuple(int(x) for x in re.findall(r"\d+", current)):
            return best
    return None


def scan_containers(workflow_dir: Path) -> list[UpdateCandidate]:
    refs: dict[tuple[str, str], list[str]] = {}
    for wf in sorted(workflow_dir.glob("*.y*ml")):
        for line in wf.read_text(encoding="utf-8").splitlines():
            m = CONTAINER_RE.match(line)
            if m:
                refs.setdefault((m.group(2), m.group(3)), []).append(str(wf))
    candidates: list[UpdateCandidate] = []
    for (image, tag), files in sorted(refs.items()):
        new = latest_container_tag(image, tag)
        if new:
            candidates.append(
                UpdateCandidate(
                    key=f"container-{image}-{tag}",
                    kind="container",
                    display_name=image,
                    current_version=tag,
                    new_version=new,
                    bump_type="image",
                    target_files=sorted(set(files)),
                )
            )
    return candidates


def apply_container_updates(updates: list[UpdateCandidate]) -> bool:
    container_updates = {(u.display_name, u.current_version): u for u in updates if u.kind == "container"}
    if not container_updates:
        return False
    changed = False
    for file_str in sorted({f for u in container_updates.values() for f in u.target_files}):
        path = Path(file_str)
        text = path.read_text(encoding="utf-8")
        out: list[str] = []
        for line in text.splitlines(keepends=True):
            newline = "\n" if line.endswith("\n") else ""
            m = CONTAINER_RE.match(line.rstrip("\r\n"))
            update = container_updates.get((m.group(2), m.group(3))) if m else None
            if m and update:
                out.append(f"{m.group(1)}{m.group(2)}:{update.new_version}{m.group(4)}{newline}")
                changed = True
            else:
                out.append(line)
        path.write_text("".join(out), encoding="utf-8")
    # Cache keys name the Fedora release; keep them in step with the image.
    for u in container_updates.values():
        if u.display_name != "fedora":
            continue
        for file_str in u.target_files:
            path = Path(file_str)
            text = path.read_text(encoding="utf-8")
            new_text = text.replace(f"fedora-{u.current_version}-", f"fedora-{u.new_version}-")
            if new_text != text:
                path.write_text(new_text, encoding="utf-8")
    return changed


# ---------------------------------------------------------------------------
# Vulnerability scan (govulncheck, backed by the Go vulnerability database)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class GoVuln:
    id: str
    module: str
    version: str
    fixed_version: str
    reachable: bool  # called from this project's code (symbol scan) rather than only required
    aliases: list[str] = dataclasses.field(default_factory=list)

    @property
    def url(self) -> str:
        return f"https://pkg.go.dev/vuln/{self.id}"

    def advisory(self) -> dict:
        cves = [a for a in self.aliases if a.startswith("CVE-")]
        return {"id": self.id, "cves": cves, "url": self.url}


def run_govulncheck(args: list[str], env: dict[str, str] | None = None) -> tuple[list[GoVuln], bool, str]:
    proc = run_cmd(["govulncheck", "-format", "json", *args], check=False, env=env)
    if proc.returncode != 0:
        return [], False, extract_error_excerpt(proc.stderr or proc.stdout, 15)
    try:
        messages = go_json_stream(proc.stdout)
    except json.JSONDecodeError as exc:
        return [], False, f"could not parse govulncheck output: {exc}"
    aliases = {m["osv"]["id"]: m["osv"].get("aliases") or [] for m in messages if "osv" in m}
    found: dict[tuple[str, str], GoVuln] = {}
    for m in messages:
        finding = m.get("finding")
        if not finding or not finding.get("trace"):
            continue
        frame = finding["trace"][0]
        module = frame.get("module", "")
        key = (finding["osv"], module)
        reachable = bool(frame.get("function"))
        existing = found.get(key)
        if existing:
            existing.reachable = existing.reachable or reachable
            continue
        found[key] = GoVuln(
            id=finding["osv"],
            module=module,
            version=frame.get("version", ""),
            fixed_version=finding.get("fixed_version", ""),
            reachable=reachable,
            aliases=aliases.get(finding["osv"], []),
        )
    return sorted(found.values(), key=lambda v: (v.module, v.id)), True, ""


def scan_vulnerabilities() -> tuple[list[GoVuln], list[str]]:
    """
    Scans every package (the GTK app needs cgo and the GTK headers) with govulncheck. Its JSON
    reports vulnerabilities in required modules and the toolchain's standard library, and marks
    those this project's code actually calls. Without the GTK headers it falls back to the
    packages that build without cgo and reports the scan as incomplete.
    """
    vulns, ok, err = run_govulncheck(["./..."])
    if ok:
        return vulns, []
    problems = [f"`govulncheck ./...` failed; only the packages that build without cgo were scanned.\n```text\n{err}\n```"]
    vulns, ok, err = run_govulncheck(SYMBOL_SCAN_PACKAGES, env={"CGO_ENABLED": "0"})
    if not ok:
        problems.append(f"`govulncheck` failed; the vulnerability scan is incomplete.\n```text\n{err}\n```")
    return vulns, problems


def mark_security(candidates: list[UpdateCandidate], vulns: list[GoVuln]) -> None:
    """Flags candidates that fix a known vulnerability and records the smallest fixing version."""
    for c in candidates:
        if c.kind == "go-toolchain":
            hits = [v for v in vulns if v.module == "stdlib"]
            fixed = [v.fixed_version for v in hits if v.fixed_version]
            if hits:
                c.is_security = True
                c.advisories = [v.advisory() for v in hits]
                if fixed:
                    need = max(fixed, key=lambda f: go_semver_key(f.removeprefix("go").lstrip("v")))
                    need = "go" + need.removeprefix("go").lstrip("v")
                    if go_version_gt(c.new_version.removeprefix("go"), need.removeprefix("go")):
                        c.fixed_version = need
        elif c.kind == "go-module":
            modules = {spec.rsplit("@", 1)[0] for spec in c.coords}
            hits = [v for v in vulns if v.module in modules]
            if hits:
                c.is_security = True
                c.advisories = [v.advisory() for v in hits]
                if len(modules) == 1 and all(v.fixed_version for v in hits):
                    need = max((v.fixed_version for v in hits), key=go_semver_key)
                    if go_version_gt(c.new_version, need):
                        c.fixed_version = need


def format_vuln_line(v: GoVuln, why: str) -> str:
    fix = f"fixed in `{v.fixed_version}`" if v.fixed_version else "no fix released"
    where = "called by this project" if v.reachable else "not called by this project's non-GTK code"
    return f"- [{v.id}]({v.url}) in `{v.module}@{v.version}` ({fix}; {where}; {why})"
# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------


def run_build_and_tests() -> BuildTestResult:
    for step_name, cmd in CHECK_STEPS:
        proc = run_cmd(cmd, check=False)
        if proc.returncode != 0:
            combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
            return BuildTestResult(passed=False, failed_step=step_name, error_excerpt=extract_error_excerpt(combined))
    return BuildTestResult(passed=True)


def apply_updates_clean(updates: list[UpdateCandidate]) -> BuildTestResult:
    """Applies `updates` to the working tree; a failed `go get`/`go mod tidy` is a failed result."""
    apply_action_updates(updates)
    apply_container_updates(updates)
    try:
        apply_go_updates(updates)
    except RuntimeError as exc:
        return BuildTestResult(passed=False, failed_step="Resolve modules (`go get` / `go mod tidy`)", error_excerpt=extract_error_excerpt(str(exc)))
    return BuildTestResult(passed=True)


def apply_and_verify(updates: list[UpdateCandidate]) -> BuildTestResult:
    applied = apply_updates_clean(updates)
    return run_build_and_tests() if applied.passed else applied


def reset_working_tree() -> None:
    run_cmd(["git", "reset", "--hard", "HEAD"], check=True)
    run_cmd(["git", "clean", "-fd"], check=True)


def verify_in_isolation(candidate: UpdateCandidate, base_branch: str) -> BuildTestResult:
    run_cmd(["git", "checkout", "-B", "chore/tmp-isolate", base_branch], check=True)
    res = apply_and_verify([candidate])
    reset_working_tree()
    run_cmd(["git", "checkout", base_branch], check=True)
    return res


def with_fixed_version(candidate: UpdateCandidate) -> UpdateCandidate | None:
    """The candidate moved to the smallest version that fixes its advisories, if that differs."""
    fixed = candidate.fixed_version
    if not fixed or fixed == candidate.new_version:
        return None
    if candidate.kind == "go-toolchain":
        return dataclasses.replace(candidate, new_version=fixed)
    if candidate.kind == "go-module" and len(candidate.coords) == 1:
        module = candidate.coords[0].rsplit("@", 1)[0]
        return dataclasses.replace(candidate, new_version=fixed, coords=[f"{module}@{fixed}"])
    return None


def select_passing_updates(
    updates: list[UpdateCandidate],
    base_branch: str,
) -> tuple[list[UpdateCandidate], list[HeldUpdate], bool]:
    """
    Verifies all updates together; on failure isolates them so one bad update doesn't block the rest.
    Returns the passing updates, the held ones, and whether the passing set was verified together.
    """
    run_cmd(["git", "checkout", "-B", UPDATE_BRANCH, base_branch], check=True)
    together = apply_and_verify(updates)
    reset_working_tree()
    run_cmd(["git", "checkout", base_branch], check=True)
    if together.passed:
        return updates, [], True

    passing: list[UpdateCandidate] = []
    held: list[HeldUpdate] = []
    for idx, candidate in enumerate(updates):
        if idx >= MAX_ISOLATIONS:
            held.append(HeldUpdate(candidate, "Not verified this run (isolation limit reached); retried next run"))
            continue
        res = verify_in_isolation(candidate, base_branch)
        if res.passed:
            passing.append(candidate)
            continue
        # A security update that fails at the latest version may still work at the first fixed release.
        fallback = with_fixed_version(candidate)
        if fallback and verify_in_isolation(fallback, base_branch).passed:
            passing.append(fallback)
            continue
        held.append(HeldUpdate(candidate, f"Failed {res.failed_step}", res.error_excerpt))
    return passing, held, False


def format_candidate_table(candidates: list[UpdateCandidate]) -> str:
    rows = [
        "| Dependency | Type | Current | Proposed | Bump | Security |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for c in candidates:
        sec = ", ".join(a["cves"][0] if a.get("cves") else a["id"] for a in c.advisories) if c.is_security else "No"
        rows.append(
            f"| `{c.display_name}` | {c.kind} | `{c.current_version}` | `{c.new_version}` | {c.bump_type} | {sec} |"
        )
    return "\n".join(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=f"{PROJECT_NAME} periodic dependency & security check")
    parser.add_argument("--dry-run", action="store_true", help="Scan and report only without opening PRs")
    parser.add_argument("--next-tag", action="store_true", help="Compute and print next x.y.(z+1) release tag and exit")
    parser.add_argument(
        "--plan", action="store_true",
        help="Apply every Go module and toolchain update to the working tree, unverified and uncommitted, and exit",
    )
    parser.add_argument("--workflows-dir", default=".github/workflows", help="Path to workflows directory")
    args = parser.parse_args()

    if args.next_tag:
        print(get_next_patch_tag_from_git())
        return 0

    if not Path("go.mod").exists():
        print("go.mod not found; run from the repository root", file=sys.stderr)
        return 1

    if args.plan:
        # The update this run will most likely ship (it is usually verified in full), applied so
        # the warm-up jobs can build their CI caches for it while this run verifies it.
        candidates, _ = scan_go_modules()
        toolchain_candidate, _ = scan_go_toolchain()
        if toolchain_candidate:
            candidates.append(toolchain_candidate)
        if not apply_updates_clean(candidates).passed:
            reset_working_tree()
        return 0

    # Problems that make this run's result untrustworthy or need a human; reported as a failed job.
    attention: list[str] = []
    maintenance_token = os.environ.get("MAINTENANCE_TOKEN") or None
    dry_run = args.dry_run
    if not maintenance_token and not dry_run:
        attention.append(
            "The `MAINTENANCE_TOKEN` secret is not set, so updates were only reported: it is needed to "
            "open the PR so CI runs, to update workflow files and to publish the release."
        )
        dry_run = True

    # 1. Vulnerability scan of the current tree
    vulns, problems = scan_vulnerabilities()
    attention.extend(problems)

    # 2. Discover updates
    candidates, problems = scan_go_modules()
    attention.extend(problems)
    toolchain_candidate, problem = scan_go_toolchain()
    if problem:
        attention.append(problem)
    if toolchain_candidate:
        candidates.append(toolchain_candidate)
    gh_token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    workflows_dir = Path(args.workflows_dir)
    candidates.extend(scan_github_actions(workflows_dir, gh_token))
    candidates.extend(scan_containers(workflows_dir))
    mark_security(candidates, vulns)

    report_lines = [f"## {PROJECT_NAME} Dependency & Security Scan\n"]
    if candidates:
        report_lines.append(format_candidate_table(candidates))
    else:
        report_lines.append("Go modules, the Go toolchain, GitHub Actions and container images are up to date.")
    if vulns:
        report_lines.append("\n### Vulnerabilities Found Before Updating")
        report_lines.extend(format_vuln_line(v, "current version") for v in vulns)

    held: list[HeldUpdate] = []
    if dry_run:
        if attention:
            report_lines.append("\n### Needs Attention")
            report_lines.extend(f"- {a}" for a in attention)
        write_summary("\n".join(report_lines) + "\n")
        write_github_outputs({"merged": "false", "attention": "true" if attention else "false"})
        return 0

    run_cmd(["git", "config", "user.name", GIT_USER_NAME], check=True)
    run_cmd(["git", "config", "user.email", GIT_USER_EMAIL], check=True)
    base_branch = run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], check=True).stdout.strip() or "main"
    base_sha = run_cmd(["git", "rev-parse", "HEAD"], check=True).stdout.strip()

    ensure_label("dependencies", "0E8A16", "Dependency updates")
    ensure_label("automated", "1D76DB", "Automated maintenance PR")
    ensure_label("security", "B60205", "Security vulnerability fix")
    ensure_label("action-needed", "D93F0B", "Automated update failed or requires manual action")

    execution_notes: list[str] = []
    merged = False

    # 3. Verify, open a single PR with every passing update, wait for CI and merge it
    passing, failed, verified_together = select_passing_updates(candidates, base_branch) if candidates else ([], [], True)
    held.extend(failed)
    remaining_vulns = vulns
    if passing:
        run_cmd(["git", "checkout", "-B", UPDATE_BRANCH, base_branch], check=True)
        combined = apply_updates_clean(passing) if verified_together else apply_and_verify(passing)
        if not combined.passed:
            reset_working_tree()
            run_cmd(["git", "checkout", base_branch], check=True)
            held.extend(HeldUpdate(c, "Passed alone but failed combined with the other updates", combined.error_excerpt) for c in passing)
            passing = []
        else:
            # What is still vulnerable once every passing update is in.
            remaining_vulns, problems = scan_vulnerabilities()
            attention.extend(problems)

    if passing:
        has_security = any(c.is_security for c in passing)
        title = "chore(deps): dependency updates" + (" (security)" if has_security else "")
        run_cmd(["git", "add", "-A"], check=True)
        run_cmd(["git", "commit", "-m", title], check=True)
        head_sha = run_cmd(["git", "rev-parse", "HEAD"], check=True).stdout.strip()
        body = (
            "Automated dependency update, verified with " + " and ".join(name for name, _ in CHECK_STEPS) + ".\n"
            f"It is fast-forwarded onto `{base_branch}` automatically once the `{CI_WORKFLOW_NAME}` workflow passes, then the next patch release is published.\n\n"
            f"{format_candidate_table(passing)}\n"
        )
        if held:
            body += "\nHeld back (see the `action-needed` issue): " + ", ".join(f"`{h.candidate.display_name}`" for h in held) + "\n"
        labels = ["dependencies", "automated"] + (["security"] if has_security else [])
        wait_for_cache_warming()
        pr_num, _ = upsert_pr(UPDATE_BRANCH, base_branch, title, body, labels, maintenance_token)
        run_cmd(["git", "checkout", base_branch], check=True)

        if pr_num is None:
            attention.append("Could not open the dependency update PR.")
        else:
            ci_ok, ci_info = wait_for_ci(UPDATE_BRANCH, head_sha, event="pull_request", timeout_s=3 * 60 * 60)
            if not ci_ok:
                attention.append(f"CI did not pass on PR #{pr_num} ({ci_info}); it was left open.")
                run_cmd(["gh", "pr", "comment", str(pr_num), "--body", f"Not merged automatically: CI did not pass ({ci_info})."], check=False)
            else:
                # Pushed with MAINTENANCE_TOKEN (the checkout's credentials): it may change workflow
                # files, and only a push by a personal token fires dependency-merge-release.yml, which
                # publishes the release once GitHub marks the PR merged.
                pr_merged, merge_err = fast_forward_main(base_branch, base_sha, head_sha)
                if pr_merged:
                    merged = True
                    execution_notes.append(
                        f"- Merged PR #{pr_num} with {len(passing)} update(s); `dependency-merge-release.yml` publishes the release."
                    )
                else:
                    attention.append(f"PR #{pr_num} passed CI but could not be fast-forwarded onto `{base_branch}` ({merge_err}); it was left open.")
                    run_cmd(
                        ["gh", "pr", "comment", str(pr_num), "--body",
                         f"CI passed but the automatic fast-forward failed; the next run rebuilds the update on the current `{base_branch}`. "
                         f"To merge by hand, rebase onto `{base_branch}` and push it there; a release is published on merge.\n\n```text\n{merge_err}\n```"],
                        check=False,
                    )

    # 4. Keep the tracking issues in sync (and close them once resolved)
    held_body = None
    if held:
        held_body = (
            "These dependency updates were held back by the weekly maintenance run and need a manual fix. "
            "This issue is updated on every run and closed when nothing is held.\n\n"
            + "\n".join(
                f"### `{h.candidate.display_name}` `{h.candidate.current_version}` → `{h.candidate.new_version}`\n"
                f"{h.reason}\n"
                + (f"\n<details><summary>Error excerpt</summary>\n\n```text\n{h.details}\n```\n\n</details>\n" if h.details else "")
                for h in held
            )
        )
    if not upsert_tracking_issue(HELD_ISSUE_MARKER, "deps: dependency updates need manual action", held_body, ["action-needed", "dependencies"]):
        attention.append("Could not update the held-updates tracking issue.")

    security_lines = [
        format_vuln_line(v, "still present after this run's updates" if passing else "no verified update fixes it")
        for v in remaining_vulns
    ]
    if security_lines:
        report_lines.append("\n### Vulnerabilities Not Fixed By This Run")
        report_lines.extend(security_lines)
    security_body = None
    if security_lines:
        security_body = (
            "govulncheck reports vulnerabilities that the automated update could not fix. "
            "This issue is updated on every run and closed once they are gone.\n\n" + "\n".join(security_lines)
        )
    # Only close the security issue when the scan was complete; otherwise a lookup failure would hide real findings.
    if security_body is not None or not attention:
        if not upsert_tracking_issue(SECURITY_ISSUE_MARKER, "security(deps): vulnerabilities need manual action", security_body, ["security", "action-needed"]):
            attention.append("Could not update the security tracking issue.")

    write_github_outputs({"merged": "true" if merged else "false", "attention": "true" if attention else "false"})

    if held:
        execution_notes.append(f"- Held back {len(held)} update(s); see the `action-needed` issue.")
    summary = report_lines + ["\n### Actions Taken"] + (execution_notes or ["- No PR changes needed."])
    if attention:
        summary += ["\n### Needs Attention"] + [f"- {a}" for a in attention]
    write_summary("\n".join(summary) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
