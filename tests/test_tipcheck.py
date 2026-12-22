"""Black-box tests for tipcheck.py. Stdlib unittest only.

Each test builds a real git repository in a temp dir and drives the CLI with
subprocess.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TIPCHECK = os.path.join(os.path.dirname(HERE), "tipcheck.py")
ZEROS = "0" * 40


class TipcheckTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="tipcheck-test-"))
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        self.env = dict(os.environ)
        self.env["GIT_CONFIG_NOSYSTEM"] = "1"
        self.env["GIT_CONFIG_GLOBAL"] = os.devnull
        self.env["GIT_CEILING_DIRECTORIES"] = self.tmp
        self.env["GIT_TERMINAL_PROMPT"] = "0"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- helpers -------------------------------------------------------

    def git(self, *args, cwd=None):
        proc = subprocess.run(
            ["git"] + list(args),
            cwd=cwd or self.repo,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        )
        if proc.returncode != 0:
            self.fail("git %s failed: %s" % (" ".join(args), proc.stderr))
        return proc.stdout.strip()

    def init_repo(self):
        self.git("init", "-b", "main")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test User")
        self.git("config", "commit.gpgsign", "false")

    def commit(self, name, content, message):
        full = os.path.join(self.repo, name)
        with open(full, "w") as fh:
            fh.write(content)
        self.git("add", name)
        self.git("commit", "-m", message)
        return self.git("rev-parse", "HEAD")

    def make_main(self):
        """Repo on main with one commit; returns the sha."""
        self.init_repo()
        return self.commit("base.txt", "base\n", "base commit")

    def make_healthy(self):
        """main with one commit, feature one commit ahead and checked out."""
        self.make_main()
        self.git("checkout", "-b", "feature")
        return self.commit("feature.txt", "feature\n", "feature work")

    def run_cli(self, args, cwd=None, stdin=None):
        proc = subprocess.run(
            [sys.executable, TIPCHECK] + list(args),
            cwd=cwd or self.repo,
            env=self.env,
            input=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        )
        return proc.returncode, proc.stdout, proc.stderr

    def check_json(self, *extra):
        rc, out, err = self.run_cli(["check", self.repo, "--json"] + list(extra))
        try:
            info = json.loads(out)
        except ValueError:
            self.fail("stdout was not JSON (rc=%s): %r %r" % (rc, out, err))
        return rc, info

    @staticmethod
    def codes(info):
        return [f["code"] for f in info["flags"]]

    def hook(self, command, cwd=None):
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "cwd": cwd or self.repo,
        }
        return self.run_cli(["hook"], stdin=json.dumps(payload))


class CheckVerdictTests(TipcheckTestCase):
    def test_healthy_feature_branch_ok(self):
        self.make_healthy()
        rc, info = self.check_json()
        self.assertEqual(rc, 0)
        self.assertEqual(info["verdict"], "OK")
        self.assertEqual(info["flags"], [])
        self.assertEqual(info["unique_commits"], 1)
        self.assertEqual(info["branch"], "feature")
        self.assertEqual(info["base"], "main")

    def test_tip_equals_base_blocks(self):
        self.make_main()
        self.git("checkout", "-b", "feature")
        rc, info = self.check_json()
        self.assertEqual(rc, 1)
        self.assertEqual(info["verdict"], "BLOCK")
        self.assertIn("HEAD-EQUALS-BASE", self.codes(info))
        self.assertEqual(info["unique_commits"], 0)

    def test_branch_behind_main_blocks(self):
        self.make_main()
        self.git("branch", "feature")
        self.commit("later.txt", "later\n", "main moves on")
        rc, info = self.check_json("--branch", "feature")
        self.assertEqual(rc, 1)
        self.assertEqual(info["verdict"], "BLOCK")
        self.assertNotEqual(info["tip"], info["base_tip"])
        self.assertIn("NO-UNIQUE-COMMITS", self.codes(info))
        self.assertNotIn("HEAD-EQUALS-BASE", self.codes(info))

    def test_tree_equals_base_blocks(self):
        self.make_main()
        self.git("checkout", "-b", "feature")
        self.commit("temp.txt", "temp\n", "add temp")
        self.git("revert", "--no-edit", "HEAD")
        rc, info = self.check_json()
        self.assertEqual(rc, 1)
        self.assertGreater(info["unique_commits"], 0)
        self.assertIn("TREE-EQUALS-BASE", self.codes(info))
        self.assertEqual(info["verdict"], "BLOCK")


class StateTests(TipcheckTestCase):
    def test_rebase_in_progress_blocks(self):
        self.make_healthy()
        os.makedirs(os.path.join(self.repo, ".git", "rebase-merge"))
        rc, info = self.check_json()
        self.assertEqual(rc, 1)
        self.assertEqual(info["verdict"], "BLOCK")
        self.assertIn("REBASE-IN-PROGRESS", self.codes(info))

    def test_merge_in_progress_blocks(self):
        self.make_healthy()
        main_sha = self.git("rev-parse", "main")
        with open(os.path.join(self.repo, ".git", "MERGE_HEAD"), "w") as fh:
            fh.write(main_sha + "\n")
        rc, info = self.check_json()
        self.assertEqual(rc, 1)
        self.assertEqual(info["verdict"], "BLOCK")
        self.assertIn("MERGE-IN-PROGRESS", self.codes(info))

    def test_dirty_tree_warns(self):
        self.make_healthy()
        with open(os.path.join(self.repo, "feature.txt"), "w") as fh:
            fh.write("changed\n")
        rc, info = self.check_json()
        self.assertEqual(rc, 0)
        self.assertEqual(info["verdict"], "WARN")
        self.assertIn("DIRTY-TREE", self.codes(info))

    def test_dirty_tree_strict_fails(self):
        self.make_healthy()
        with open(os.path.join(self.repo, "feature.txt"), "w") as fh:
            fh.write("changed\n")
        rc, info = self.check_json("--strict")
        self.assertEqual(rc, 1)
        self.assertEqual(info["verdict"], "WARN")

    def test_detached_head_flag(self):
        tip = self.make_healthy()
        self.git("checkout", "--detach", tip)
        rc, info = self.check_json()
        self.assertIn("DETACHED-HEAD", self.codes(info))
        self.assertIsNone(info["branch"])


class RemoteTests(TipcheckTestCase):
    def test_commits_dropped_and_force_required(self):
        self.make_healthy()
        self.git("checkout", "-b", "side", "main")
        remote_only = self.commit("remote.txt", "remote\n", "remote only work")
        self.git("update-ref", "refs/remotes/origin/feature", remote_only)
        self.git("checkout", "feature")
        self.git("branch", "-D", "side")
        rc, info = self.check_json("--branch", "feature")
        self.assertEqual(rc, 1)
        self.assertEqual(info["verdict"], "BLOCK")
        self.assertIn("COMMITS-DROPPED", self.codes(info))
        self.assertIn("FORCE-REQUIRED", self.codes(info))
        dropped = [f for f in info["flags"] if f["code"] == "COMMITS-DROPPED"][0]
        self.assertIn("remote only work", dropped["message"])

    def test_fast_forward_remote_has_no_force_flags(self):
        self.make_healthy()
        base_sha = self.git("rev-parse", "main")
        self.git("update-ref", "refs/remotes/origin/feature", base_sha)
        rc, info = self.check_json("--branch", "feature")
        self.assertEqual(rc, 0)
        self.assertNotIn("COMMITS-DROPPED", self.codes(info))
        self.assertNotIn("FORCE-REQUIRED", self.codes(info))
        self.assertEqual(info["remote_tip"], base_sha)


class OutputTests(TipcheckTestCase):
    def test_not_a_repo_exits_2(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        rc, out, err = self.run_cli(["check", plain], cwd=plain)
        self.assertEqual(rc, 2)
        self.assertIn("not a git work tree", err)

    def test_json_output_has_expected_keys(self):
        self.make_healthy()
        rc, out, err = self.run_cli(["check", self.repo, "--json"])
        self.assertEqual(rc, 0)
        info = json.loads(out)
        for key in ("verdict", "flags", "unique_commits"):
            self.assertIn(key, info)
        self.assertIsInstance(info["flags"], list)

    def test_quiet_prints_single_verdict_line(self):
        self.make_healthy()
        rc, out, err = self.run_cli(["check", self.repo, "--quiet"])
        self.assertEqual(rc, 0)
        lines = out.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("VERDICT"))

    def test_default_output_has_verdict_line(self):
        self.make_healthy()
        rc, out, err = self.run_cli(["check", self.repo])
        self.assertEqual(rc, 0)
        self.assertIn("VERDICT: OK", out)


class HookTests(TipcheckTestCase):
    def test_hook_denies_force_push_when_tip_equals_base(self):
        self.make_main()
        self.git("checkout", "-b", "feature")
        rc, out, err = self.hook("git push --force-with-lease origin feature")
        self.assertEqual(rc, 2)
        decision = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertEqual(decision["hookEventName"], "PreToolUse")
        self.assertIn("HEAD-EQUALS-BASE", decision["permissionDecisionReason"])

    def test_hook_allows_non_push_command(self):
        self.make_main()
        self.git("checkout", "-b", "feature")
        rc, out, err = self.hook("git status")
        self.assertEqual(rc, 0)
        self.assertNotIn("deny", out)

    def test_hook_allows_healthy_push(self):
        self.make_healthy()
        rc, out, err = self.hook("git push origin feature")
        self.assertEqual(rc, 0)
        self.assertNotIn("deny", out)


class PrePushTests(TipcheckTestCase):
    def test_pre_push_blocks_tip_equal_to_base(self):
        self.make_healthy()
        main_sha = self.git("rev-parse", "main")
        old_feature = self.git("rev-parse", "feature")
        line = "refs/heads/feature %s refs/heads/feature %s\n" % (main_sha, old_feature)
        rc, out, err = self.run_cli(["pre-push"], stdin=line)
        self.assertEqual(rc, 1)
        self.assertIn("HEAD-EQUALS-BASE", err)
        self.assertIn("blocked", err)

    def test_pre_push_allows_healthy_branch(self):
        feature_sha = self.make_healthy()
        line = "refs/heads/feature %s refs/heads/feature %s\n" % (feature_sha, ZEROS)
        rc, out, err = self.run_cli(["pre-push"], stdin=line)
        self.assertEqual(rc, 0)
        self.assertEqual(err, "")


class ArgumentTests(TipcheckTestCase):
    def test_explicit_base_works(self):
        self.make_healthy()
        rc, info = self.check_json("--base", "main")
        self.assertEqual(rc, 0)
        self.assertEqual(info["verdict"], "OK")
        self.assertEqual(info["base"], "main")

    def test_unknown_base_exits_2(self):
        self.make_healthy()
        rc, out, err = self.run_cli(["check", self.repo, "--base", "nonexistent-ref"])
        self.assertEqual(rc, 2)
        self.assertIn("does not resolve", err)

    def test_no_subcommand_exits_2(self):
        rc, out, err = self.run_cli([], cwd=self.tmp)
        self.assertEqual(rc, 2)
        self.assertIn("usage", err)

    def test_help_exits_0(self):
        rc, out, err = self.run_cli(["--help"], cwd=self.tmp)
        self.assertEqual(rc, 0)
        self.assertIn("usage", out)

    def test_unknown_command_exits_2(self):
        rc, out, err = self.run_cli(["bogus"], cwd=self.tmp)
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
