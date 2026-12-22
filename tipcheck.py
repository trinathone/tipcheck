#!/usr/bin/env python3
"""tipcheck: a content-aware pre-push check.

Blocks a push whose new tip would close its own pull request (the tip equals
the base branch tip, or has no commits of its own, or an empty diff versus the
base) or would drop commits that exist on the remote. It also notices
in-progress rebase, merge, cherry-pick and revert states.

Read-only: it only runs git plumbing and reporting commands through
subprocess, never touches the network, and never modifies the repository.

Commands:
  check [path]   run the checks on a work tree and print a verdict
  hook           Claude Code PreToolUse hook (reads JSON on stdin)
  pre-push       git pre-push hook (reads ref lines on stdin)

Exit codes: 0 ok, 1 blocked (or warned with --strict), 2 usage or not a repo.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

USAGE = """usage: tipcheck <command> [options]

commands:
  check [path] [--branch NAME] [--base REF] [--remote NAME] [--json] [--quiet] [--strict]
      Check whether pushing the branch tip would close its own PR or drop
      remote commits. Exit 1 on BLOCK (or WARN with --strict), 2 on usage error.
  hook [--base REF]
      Claude Code PreToolUse hook. Reads JSON on stdin; denies git push
      commands whose verdict is BLOCK (exit 2). Fails open on internal errors.
  pre-push [--base REF]
      git pre-push hook. Reads '<local ref> <local sha> <remote ref> <remote sha>'
      lines on stdin; exit 1 if any pushed branch is BLOCK.

options:
  -h, --help    show this help
"""

ZEROS = re.compile(r"^0+$")
BASE_CANDIDATES = ["origin/main", "origin/master", "main", "master"]
SEVERITY_RANK = {"CRITICAL": 3, "HIGH": 3, "MEDIUM": 2, "LOW": 1}


def git(path: str, *args: str) -> Optional[str]:
    """Run a git command in path; return stripped stdout or None on failure."""
    try:
        proc = subprocess.run(
            ["git", "-C", path] + list(args),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        )
    except (OSError, ValueError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def resolve(path: str, ref: str) -> Optional[str]:
    """Resolve a ref to a commit sha, or None."""
    out = git(path, "rev-parse", "--verify", "--quiet", ref + "^{commit}")
    return out or None


def is_ancestor(path: str, older: str, newer: str) -> Optional[bool]:
    """True/False from merge-base --is-ancestor, None if it could not run."""
    try:
        proc = subprocess.run(
            ["git", "-C", path, "merge-base", "--is-ancestor", older, newer],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
        )
    except (OSError, ValueError):
        return None
    if proc.returncode == 0:
        return True
    if proc.returncode == 1:
        return False
    return None


def count_commits(path: str, rng: str) -> Optional[int]:
    out = git(path, "rev-list", "--count", rng)
    if out is None:
        return None
    try:
        return int(out)
    except ValueError:
        return None


def make_flag(code: str, severity: str, message: str) -> Dict[str, str]:
    return {"code": code, "severity": severity, "message": message}


def base_short_name(path: str, name: str) -> str:
    """Strip a leading remote name from a remote-tracking ref name."""
    if "/" in name and git(path, "rev-parse", "--verify", "--quiet", "refs/remotes/" + name):
        return name.split("/", 1)[1]
    return name


def pick_base(path: str, branch: Optional[str], base_arg: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """Return (base name, base tip sha). Raises ValueError if --base is unresolvable."""
    if base_arg:
        sha = resolve(path, base_arg)
        if sha is None:
            raise ValueError("base ref does not resolve: " + base_arg)
        return base_arg, sha
    for cand in BASE_CANDIDATES:
        if branch is not None and cand == branch and resolve(path, "refs/heads/" + cand):
            continue
        sha = resolve(path, cand)
        if sha:
            return cand, sha
    return None, None


def state_flags(path: str) -> List[Dict[str, str]]:
    """Flags for in-progress operations and a dirty work tree."""
    flags: List[Dict[str, str]] = []

    def exists(name: str) -> bool:
        p = git(path, "rev-parse", "--git-path", name)
        if not p:
            return False
        if not os.path.isabs(p):
            p = os.path.join(path, p)
        return os.path.exists(p)

    if exists("rebase-merge") or exists("rebase-apply"):
        flags.append(make_flag(
            "REBASE-IN-PROGRESS", "CRITICAL",
            "A rebase is in progress, so HEAD is a half-built intermediate state. "
            "Finish or abort the rebase before pushing."))
    if exists("MERGE_HEAD"):
        flags.append(make_flag(
            "MERGE-IN-PROGRESS", "CRITICAL",
            "A merge is in progress and not yet committed. Finish or abort it before pushing."))
    if exists("CHERRY_PICK_HEAD"):
        flags.append(make_flag(
            "CHERRY-PICK-IN-PROGRESS", "HIGH",
            "A cherry-pick is in progress. Finish or abort it before pushing."))
    if exists("REVERT_HEAD"):
        flags.append(make_flag(
            "REVERT-IN-PROGRESS", "HIGH",
            "A revert is in progress. Finish or abort it before pushing."))
    status = git(path, "status", "--porcelain")
    if status:
        n = len([ln for ln in status.splitlines() if ln.strip()])
        flags.append(make_flag(
            "DIRTY-TREE", "LOW",
            "%d changed path(s) in the work tree; they are not in the push." % n))
    return flags


def collect_flags(
    path: str,
    branch: Optional[str],
    tip: str,
    base_arg: Optional[str],
    remote_tip: Optional[str],
) -> Dict[str, Any]:
    """Shared check logic. Returns an info dict including the flags list."""
    flags: List[Dict[str, str]] = []
    base_name, base_tip = pick_base(path, branch, base_arg)
    unique: Optional[int] = None

    if branch is None:
        flags.append(make_flag(
            "DETACHED-HEAD", "MEDIUM",
            "HEAD is detached, so there is no branch name to compare or push."))

    if base_tip is None:
        flags.append(make_flag(
            "BASE-UNKNOWN", "LOW",
            "No base ref found (tried origin/main, origin/master, main, master); base checks skipped."))
    else:
        short = base_short_name(path, base_name or "")
        unique = count_commits(path, "%s..%s" % (base_tip, tip))
        if tip == base_tip and branch != short:
            flags.append(make_flag(
                "HEAD-EQUALS-BASE", "CRITICAL",
                "The tip equals the base tip (%s). Pushing it makes the PR head match the base, "
                "and GitHub closes the PR. Restoring the branch afterwards cannot reopen it." % base_name))
        elif tip != base_tip and unique == 0:
            flags.append(make_flag(
                "NO-UNIQUE-COMMITS", "CRITICAL",
                "The branch has no commits of its own versus %s (the tip is an ancestor of the base); "
                "the PR would be empty or closed." % base_name))
        elif tip != base_tip and unique and unique > 0:
            tip_tree = git(path, "rev-parse", tip + "^{tree}")
            base_tree = git(path, "rev-parse", base_tip + "^{tree}")
            if tip_tree and tip_tree == base_tree:
                flags.append(make_flag(
                    "TREE-EQUALS-BASE", "HIGH",
                    "The tip tree is identical to the %s tree, so the diff versus base is empty." % base_name))

    flags.extend(state_flags(path))

    if remote_tip and remote_tip != tip and resolve(path, remote_tip):
        anc = is_ancestor(path, remote_tip, tip)
        if anc is False:
            dropped = count_commits(path, "%s..%s" % (tip, remote_tip))
            if dropped and dropped > 0:
                subjects = git(path, "log", "--format=%s", "-n", "5", "%s..%s" % (tip, remote_tip)) or ""
                lines = [s for s in subjects.splitlines() if s]
                listing = "; ".join(lines)
                more = " (showing 5 of %d)" % dropped if dropped > 5 else ""
                flags.append(make_flag(
                    "COMMITS-DROPPED", "HIGH",
                    "%d remote commit(s) are not in the new tip%s: %s. After a clean rebase these may be "
                    "rewritten equivalents; verify they were rewritten, not lost." % (dropped, more, listing)))
            flags.append(make_flag(
                "FORCE-REQUIRED", "MEDIUM",
                "The push is not a fast-forward of the remote tip %s and needs a force. "
                "A lease only checks the old sha, not the content." % remote_tip[:7]))

    return {
        "branch": branch,
        "tip": tip,
        "base": base_name,
        "base_tip": base_tip,
        "remote_tip": remote_tip,
        "unique_commits": unique,
        "flags": flags,
        "verdict": verdict_of(flags),
    }


def verdict_of(flags: List[Dict[str, str]]) -> str:
    sevs = [f["severity"] for f in flags]
    if "CRITICAL" in sevs or "HIGH" in sevs:
        return "BLOCK"
    if "MEDIUM" in sevs or "LOW" in sevs:
        return "WARN"
    return "OK"


def verdict_line(info: Dict[str, Any]) -> str:
    verdict = info["verdict"]
    flags = info["flags"]
    if verdict == "BLOCK":
        codes = [f["code"] for f in flags if f["severity"] in ("CRITICAL", "HIGH")]
        return "VERDICT: BLOCK. Do not push, blocking flags: %s." % ", ".join(codes)
    if verdict == "WARN":
        codes = [f["code"] for f in flags if f["severity"] in ("MEDIUM", "LOW")]
        return "VERDICT: WARN. Review before pushing, flags: %s." % ", ".join(codes)
    if info["base_tip"] is not None:
        n = info["unique_commits"]
        return "VERDICT: OK. Tip has %s unique commit(s) versus base and no blocking state." % n
    return "VERDICT: OK. No blocking state found."


def commit_summary(path: str, sha: str) -> str:
    out = git(path, "log", "-1", "--format=%h %s", sha)
    return out if out else sha[:7]


def render(path: str, info: Dict[str, Any]) -> str:
    out = ["tipcheck: will this push close its own PR?", ""]
    out.append("  branch: %s" % (info["branch"] if info["branch"] else "(detached HEAD)"))
    out.append("  tip: %s" % commit_summary(path, info["tip"]))
    if info["base_tip"]:
        out.append("  base: %s %s" % (info["base"], info["base_tip"][:7]))
    else:
        out.append("  base: unknown")
    if info["remote_tip"]:
        out.append("  remote tip: %s" % info["remote_tip"][:7])
    else:
        out.append("  remote tip: none known")
    out.append("")
    if info["flags"]:
        for f in info["flags"]:
            out.append("  [%s] %s: %s" % (f["severity"], f["code"], f["message"]))
        out.append("")
    out.append(verdict_line(info))
    return "\n".join(out)


def is_work_tree(path: str) -> bool:
    if git(path, "rev-parse", "--git-dir") is None:
        return False
    return git(path, "rev-parse", "--is-inside-work-tree") == "true"


def current_branch(path: str) -> Optional[str]:
    return git(path, "symbolic-ref", "--short", "HEAD") or None


def run_check(path: str, branch: Optional[str], base_arg: Optional[str], remote: str) -> Dict[str, Any]:
    """Resolve branch, tip and remote tip for a work tree, then collect flags.

    Raises ValueError for unresolvable input.
    """
    if branch is None:
        branch = current_branch(path)
        tip = resolve(path, "HEAD")
    else:
        tip = resolve(path, "refs/heads/" + branch) or resolve(path, branch)
    if tip is None:
        raise ValueError("cannot resolve the local tip (no commits, or unknown branch)")
    remote_tip = None
    if branch:
        remote_tip = resolve(path, "refs/remotes/%s/%s" % (remote, branch))
    return collect_flags(path, branch, tip, base_arg, remote_tip)


def parse(parser: argparse.ArgumentParser, argv: List[str], known_only: bool = False) -> Tuple[Optional[argparse.Namespace], int]:
    try:
        if known_only:
            ns, _ = parser.parse_known_args(argv)
        else:
            ns = parser.parse_args(argv)
        return ns, 0
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 2
        return None, code


def cmd_check(argv: List[str]) -> int:
    p = argparse.ArgumentParser(prog="tipcheck check", add_help=True)
    p.add_argument("path", nargs="?", default=".")
    p.add_argument("--branch")
    p.add_argument("--base")
    p.add_argument("--remote", default="origin")
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--strict", action="store_true")
    ns, code = parse(p, argv)
    if ns is None:
        return code
    if not is_work_tree(ns.path):
        sys.stderr.write("tipcheck: error: not a git work tree: %s\n" % ns.path)
        return 2
    try:
        info = run_check(ns.path, ns.branch, ns.base, ns.remote)
    except ValueError as exc:
        sys.stderr.write("tipcheck: error: %s\n" % exc)
        return 2
    if ns.json:
        print(json.dumps(info, indent=2))
    elif ns.quiet:
        print(verdict_line(info))
    else:
        print(render(ns.path, info))
    if info["verdict"] == "BLOCK":
        return 1
    if info["verdict"] == "WARN" and ns.strict:
        return 1
    return 0


PUSH_RE = re.compile(r"\bgit\b.*\bpush\b", re.DOTALL)


def cmd_hook(argv: List[str]) -> int:
    p = argparse.ArgumentParser(prog="tipcheck hook", add_help=True)
    p.add_argument("--base")
    ns, code = parse(p, argv)
    if ns is None:
        return code
    try:
        data = json.loads(sys.stdin.read())
        tool_input = data.get("tool_input") or {}
        command = tool_input.get("command") or ""
        if not isinstance(command, str) or not PUSH_RE.search(command):
            return 0
        cwd = data.get("cwd") or "."
        if not is_work_tree(cwd):
            return 0
        info = run_check(cwd, None, ns.base, "origin")
        if info["verdict"] != "BLOCK":
            return 0
        blocking = [f for f in info["flags"] if f["severity"] in ("CRITICAL", "HIGH")]
        codes = ", ".join(f["code"] for f in blocking)
        reason = "tipcheck BLOCK: %s. %s" % (codes, blocking[0]["message"])
        print(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }))
        return 2
    except Exception:
        return 0


def cmd_pre_push(argv: List[str]) -> int:
    p = argparse.ArgumentParser(prog="tipcheck pre-push", add_help=True)
    p.add_argument("--base")
    p.add_argument("rest", nargs="*")
    ns, code = parse(p, argv, known_only=True)
    if ns is None:
        return code
    blocked = False
    for line in sys.stdin.read().splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        local_ref, local_sha, remote_ref, remote_sha = parts[:4]
        if ZEROS.match(local_sha):
            continue
        if not remote_ref.startswith("refs/heads/"):
            continue
        branch = remote_ref[len("refs/heads/"):]
        remote_tip = None if ZEROS.match(remote_sha) else remote_sha
        try:
            info = collect_flags(".", branch, local_sha, ns.base, remote_tip)
        except ValueError as exc:
            sys.stderr.write("tipcheck: error: %s\n" % exc)
            return 2
        if info["verdict"] == "BLOCK":
            blocked = True
            sys.stderr.write("tipcheck: push of %s to %s blocked\n" % (local_ref, remote_ref))
            for f in info["flags"]:
                sys.stderr.write("  [%s] %s: %s\n" % (f["severity"], f["code"], f["message"]))
            sys.stderr.write(verdict_line(info) + "\n")
    return 1 if blocked else 0


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        sys.stderr.write(USAGE)
        return 2
    cmd, rest = args[0], args[1:]
    if cmd in ("-h", "--help"):
        sys.stdout.write(USAGE)
        return 0
    if cmd == "check":
        return cmd_check(rest)
    if cmd == "hook":
        return cmd_hook(rest)
    if cmd == "pre-push":
        return cmd_pre_push(rest)
    sys.stderr.write("tipcheck: unknown command: %s\n\n" % cmd)
    sys.stderr.write(USAGE)
    return 2


if __name__ == "__main__":
    sys.exit(main())
