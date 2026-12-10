import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import dependency_maintenance
from dependency_maintenance import (
    GoVuln,
    UpdateCandidate,
    apply_action_updates,
    apply_container_updates,
    compute_next_patch_tag,
    fast_forward_main,
    go_json_stream,
    go_version_gt,
    latest_container_tag,
    mark_security,
    rate_limit_wait_s,
    run_govulncheck,
    scan_containers,
    scan_go_modules,
    with_fixed_version,
)


def completed(stdout: str = "", returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)


class VersionTests(unittest.TestCase):
    def test_next_patch_tag_keeps_the_repo_style_and_ignores_other_tags(self):
        self.assertEqual("1.0.6", compute_next_patch_tag(["1.0.5", "1.0.4", "repo"]))
        self.assertEqual("v2.1.2", compute_next_patch_tag(["v2.1.1", "v2.0.0"]))
        self.assertEqual("1.0.10", compute_next_patch_tag(["1.0.9", "1.0.10-rc1"]))

    def test_go_version_ordering_handles_pseudo_versions(self):
        old = "v0.4.2-0.20261031093702-169e0f82bca8"
        new = "v0.4.2-0.20261125232918-9eed049e9141"
        self.assertTrue(go_version_gt(new, old))
        # The latest tag is older than a pseudo-version built on top of it.
        self.assertFalse(go_version_gt("v0.4.1", old))
        self.assertTrue(go_version_gt("v0.25.0", "v0.0.0-20210220032951-036812b2e83c"))
        self.assertTrue(go_version_gt("1.27.5", "1.27"))
        self.assertTrue(go_version_gt("v1.2.0", "v1.2.0-rc.1"))

    def test_go_json_stream_decodes_concatenated_objects(self):
        self.assertEqual([{"a": 1}, {"b": [2]}], go_json_stream('{"a": 1}\n{\n "b": [2]\n}\n'))


class GoModuleTests(unittest.TestCase):
    def test_branch_tracked_modules_are_grouped_and_never_downgraded(self):
        go_mod = {
            "Require": [
                {"Path": "github.com/diamondburned/gotk4/pkg", "Version": "v0.4.2-0.20261031093702-169e0f82bca8"},
                {"Path": "github.com/diamondburned/gotk4-adwaita/pkg", "Version": "v0.0.0-20261031204147-41c057c79b39"},
                {"Path": "golang.org/x/sync", "Version": "v0.24.0", "Indirect": True},
            ]
        }
        heads = {
            "github.com/diamondburned/gotk4/pkg@4": "v0.4.2-0.20261125232918-9eed049e9141",
            # Same commit as pinned: nothing to update for adwaita.
            "github.com/diamondburned/gotk4-adwaita/pkg@adw": "v0.0.0-20261031204147-41c057c79b39",
        }

        def fake_run(cmd, check=True, env=None):
            if cmd[:3] == ["go", "mod", "edit"]:
                return completed(json.dumps(go_mod))
            if cmd[:4] == ["go", "list", "-m", "-u"]:
                return completed(json.dumps({"Path": "golang.org/x/sync", "Version": "v0.24.0", "Update": {"Version": "v0.25.0"}}))
            if cmd[:4] == ["go", "list", "-m", "-json"]:
                return completed(json.dumps({"Version": heads[cmd[4]]}))
            raise AssertionError(cmd)

        with mock.patch.object(dependency_maintenance, "run_cmd", side_effect=fake_run):
            candidates, problems = scan_go_modules()
        self.assertEqual([], problems)
        by_key = {c.key: c for c in candidates}
        self.assertEqual(["golang.org/x/sync@v0.25.0"], by_key["go-golang.org/x/sync"].coords)
        group = by_key["go-group-github.com/diamondburned/gotk4/pkg+github.com/diamondburned/gotk4-adwaita/pkg"]
        self.assertEqual(["github.com/diamondburned/gotk4/pkg@v0.4.2-0.20261125232918-9eed049e9141"], group.coords)


class VulnerabilityTests(unittest.TestCase):
    GOVULNCHECK_JSON = "\n".join(
        json.dumps(m)
        for m in [
            {"config": {"go_version": "go1.27.3"}},
            {"osv": {"id": "GO-2026-6859", "aliases": ["CVE-2026-1234"]}},
            {"osv": {"id": "GO-2026-0001", "aliases": []}},
            {"finding": {"osv": "GO-2026-6859", "fixed_version": "v1.27.4",
                         "trace": [{"module": "stdlib", "version": "v1.27.3"}]}},
            {"finding": {"osv": "GO-2026-6859", "fixed_version": "v1.27.4",
                         "trace": [{"module": "stdlib", "version": "v1.27.3", "package": "net/http", "function": "Get"}]}},
            {"finding": {"osv": "GO-2026-0001", "fixed_version": "v0.25.1",
                         "trace": [{"module": "golang.org/x/sync", "version": "v0.25.0"}]}},
        ]
    )

    def test_govulncheck_findings_are_merged_per_vulnerability_and_module(self):
        with mock.patch.object(dependency_maintenance, "run_cmd", return_value=completed(self.GOVULNCHECK_JSON)):
            vulns, ok, err = run_govulncheck(["./..."])
        self.assertTrue(ok, err)
        self.assertEqual(["GO-2026-0001", "GO-2026-6859"], sorted(v.id for v in vulns))
        stdlib = next(v for v in vulns if v.module == "stdlib")
        self.assertTrue(stdlib.reachable)
        self.assertEqual(["CVE-2026-1234"], stdlib.advisory()["cves"])
        self.assertFalse(next(v for v in vulns if v.module == "golang.org/x/sync").reachable)

    def test_govulncheck_failure_is_reported_as_incomplete(self):
        with mock.patch.object(dependency_maintenance, "run_cmd", return_value=completed("", 1, "boom")):
            vulns, ok, err = run_govulncheck(["./..."])
        self.assertFalse(ok)
        self.assertEqual([], vulns)
        self.assertIn("boom", err)

    def test_security_updates_record_the_smallest_fixing_version(self):
        toolchain = UpdateCandidate("go-toolchain", "go-toolchain", "Go toolchain", "go1.27.3", "go1.27.5", "patch")
        sync = UpdateCandidate("go-golang.org/x/sync", "go-module", "golang.org/x/sync", "v0.25.0", "v0.27.0", "minor",
                               coords=["golang.org/x/sync@v0.27.0"])
        vulns = [
            GoVuln("GO-2026-6859", "stdlib", "v1.27.3", "v1.27.4", True),
            GoVuln("GO-2026-0001", "golang.org/x/sync", "v0.25.0", "v0.25.1", False),
        ]
        mark_security([toolchain, sync], vulns)
        self.assertTrue(toolchain.is_security and sync.is_security)
        self.assertEqual("go1.27.4", toolchain.fixed_version)
        fallback = with_fixed_version(sync)
        self.assertEqual(["golang.org/x/sync@v0.25.1"], fallback.coords)
        self.assertEqual("go1.27.4", with_fixed_version(toolchain).new_version)


class RateLimitTests(unittest.TestCase):
    def test_rate_limit_errors_wait_until_the_reset(self):
        with mock.patch.object(dependency_maintenance, "run_cmd", return_value=completed("1000600\n")), \
                mock.patch.object(dependency_maintenance.time, "time", return_value=1000000):
            self.assertEqual(660, rate_limit_wait_s("HTTP 403: API rate limit exceeded for user ID 1."))
        with mock.patch.object(dependency_maintenance, "run_cmd", side_effect=AssertionError("no API call")):
            self.assertIsNone(rate_limit_wait_s("HTTP 404: Not Found"))

    def test_ci_wait_sleeps_through_a_rate_limit_and_then_reads_the_result(self):
        head = "5" * 40
        responses = [
            completed("", 1, "HTTP 403: API rate limit exceeded"),
            completed(json.dumps([{"databaseId": 7, "headSha": head, "status": "completed",
                                   "conclusion": "success", "url": "https://example/run/7"}])),
        ]
        sleeps: list[float] = []
        with mock.patch.object(dependency_maintenance, "run_cmd", side_effect=lambda *a, **k: responses.pop(0)), \
                mock.patch.object(dependency_maintenance, "rate_limit_wait_s", return_value=120), \
                mock.patch.object(dependency_maintenance.time, "sleep", side_effect=sleeps.append):
            ok, info = dependency_maintenance.wait_for_ci("chore/dependency-updates", head, event="pull_request")
        self.assertTrue(ok)
        self.assertEqual("https://example/run/7", info)
        self.assertEqual([120], sleeps)


class FastForwardTests(unittest.TestCase):
    BASE, HEAD = "1" * 40, "2" * 40

    def fake_git(self, remote_main: str, parent: str, push_rc: int = 0):
        pushed: list[list[str]] = []

        def run(cmd, check=True, env=None):
            if cmd[:2] == ["git", "fetch"]:
                return completed()
            if cmd[:2] == ["git", "rev-parse"]:
                return completed((remote_main if cmd[2] == "origin/main" else parent) + "\n")
            if cmd[:2] == ["git", "push"]:
                pushed.append(cmd)
                return completed(returncode=push_rc, stderr="rejected" if push_rc else "")
            raise AssertionError(cmd)

        return run, pushed

    def test_pushes_the_ci_checked_commit_as_a_fast_forward(self):
        run, pushed = self.fake_git(self.BASE, self.BASE)
        with mock.patch.object(dependency_maintenance, "run_cmd", side_effect=run):
            ok, err = fast_forward_main("main", self.BASE, self.HEAD)
        self.assertTrue(ok, err)
        # No --force, and exactly the SHA CI ran on.
        self.assertEqual([["git", "push", "origin", f"{self.HEAD}:refs/heads/main"]], pushed)

    def test_refuses_when_main_moved(self):
        run, pushed = self.fake_git("3" * 40, self.BASE)
        with mock.patch.object(dependency_maintenance, "run_cmd", side_effect=run):
            ok, err = fast_forward_main("main", self.BASE, self.HEAD)
        self.assertFalse(ok)
        self.assertIn("moved", err)
        self.assertEqual([], pushed)

    def test_refuses_a_commit_not_built_on_main(self):
        run, pushed = self.fake_git(self.BASE, "4" * 40)
        with mock.patch.object(dependency_maintenance, "run_cmd", side_effect=run):
            ok, _ = fast_forward_main("main", self.BASE, self.HEAD)
        self.assertFalse(ok)
        self.assertEqual([], pushed)

    def test_reports_a_rejected_push(self):
        run, _ = self.fake_git(self.BASE, self.BASE, push_rc=1)
        with mock.patch.object(dependency_maintenance, "run_cmd", side_effect=run):
            ok, err = fast_forward_main("main", self.BASE, self.HEAD)
        self.assertFalse(ok)
        self.assertEqual("rejected", err)


class CacheWarmingTests(unittest.TestCase):
    ENV = {"WARM_JOBS": "gtk-warm arch-warm", "GITHUB_RUN_ID": "1", "GITHUB_REPOSITORY": "o/r"}

    def test_waits_until_every_warm_job_completed(self):
        procs = [
            completed("gtk-warm\tcompleted\narch-warm\tin_progress\n"),
            completed("", returncode=1),
            completed("gtk-warm\tcompleted\narch-warm\tcompleted\nmaintenance\tin_progress\n"),
        ]
        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch.object(dependency_maintenance, "run_cmd", side_effect=procs) as run, \
                mock.patch.object(dependency_maintenance.time, "sleep"):
            dependency_maintenance.wait_for_cache_warming()
        self.assertEqual(3, run.call_count)

    def test_does_nothing_without_warm_jobs(self):
        with mock.patch.dict(os.environ, {**self.ENV, "WARM_JOBS": ""}), \
                mock.patch.object(dependency_maintenance, "run_cmd") as run:
            dependency_maintenance.wait_for_cache_warming()
        run.assert_not_called()


class WorkflowFileTests(unittest.TestCase):
    def test_sha_pinned_actions_are_updated_with_new_sha_and_version_comment(self):
        old_sha, new_sha = "a" * 40, "b" * 40
        with tempfile.TemporaryDirectory() as tmp:
            wf = Path(tmp) / "release.yml"
            wf.write_text(f"steps:\n  - uses: actions/checkout@{old_sha} # v7.0.1\n  - uses: actions/cache@v6\n", encoding="utf-8")
            update = UpdateCandidate("action-actions-checkout-v7.0.1", "github-action", "actions/checkout",
                                     "v7.0.1", "v7.1.0", "minor", target_files=[str(wf)], new_sha=new_sha)
            self.assertTrue(apply_action_updates([update]))
            self.assertEqual(f"steps:\n  - uses: actions/checkout@{new_sha} # v7.1.0\n  - uses: actions/cache@v6\n",
                             wf.read_text(encoding="utf-8"))

    def test_container_images_and_fedora_cache_keys_are_updated(self):
        with tempfile.TemporaryDirectory() as tmp:
            wf = Path(tmp) / "release.yml"
            wf.write_text(
                "  gtk:\n    container: fedora:45\n    key: fedora-45-gtk-abc\n"
                "  arch:\n    container: archlinux:base-20261206.0.635019\n",
                encoding="utf-8",
            )
            latest = {"fedora": "46", "archlinux": "base-20261213.0.640000"}
            with mock.patch.object(dependency_maintenance, "latest_container_tag", side_effect=lambda image, cur: latest[image]):
                candidates = scan_containers(Path(tmp))
            self.assertEqual({"fedora": "46", "archlinux": "base-20261213.0.640000"},
                             {c.display_name: c.new_version for c in candidates})
            self.assertTrue(apply_container_updates(candidates))
            self.assertEqual(
                "  gtk:\n    container: fedora:46\n    key: fedora-46-gtk-abc\n"
                "  arch:\n    container: archlinux:base-20261213.0.640000\n",
                wf.read_text(encoding="utf-8"),
            )

    def test_latest_container_tag_follows_fedora_latest_and_newest_arch_snapshot(self):
        tags = {
            "fedora": [
                {"name": "latest", "digest": "sha256:45"},
                {"name": "rawhide", "digest": "sha256:46"},
                {"name": "46", "digest": "sha256:46"},
                {"name": "45", "digest": "sha256:45"},
            ],
            "archlinux": [
                {"name": "base-devel-20261213.0.640000"},
                {"name": "base-20261213.0.640000"},
                {"name": "base-20261206.0.635019"},
            ],
        }
        with mock.patch.object(dependency_maintenance, "docker_hub_tags", side_effect=lambda image: tags[image]):
            self.assertIsNone(latest_container_tag("fedora", "45"))
            self.assertEqual("45", latest_container_tag("fedora", "44"))
            self.assertEqual("base-20261213.0.640000", latest_container_tag("archlinux", "base-20261206.0.635019"))
            self.assertIsNone(latest_container_tag("archlinux", "base-20261213.0.640000"))


if __name__ == "__main__":
    unittest.main()
