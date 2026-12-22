# tipcheck: will this push close its own PR?

`--force-with-lease` feels safe. It only checks that the remote branch still points where you last saw it. It says nothing about what you are about to put there. If your new tip is the base branch itself, the lease passes, the push lands, and GitHub closes your pull request because its head now matches its base. Restoring the branch does not reopen it.

## Evidence

On Dec 10, 2026 a developer reported in anthropics/claude-code issue 116228 that an agent chained `git rebase origin/main` and a force-with-lease push in one shell command. The rebase stopped on conflicts in 20 files, so HEAD was still the main tip. The push replaced an approved 39-file PR branch with main. GitHub closed the PR. The agent restored the branch, GitHub refused to reopen it, and the review history, approvals and QA stayed stranded on a closed PR. The code itself was intact. This is cited as reported; the session log was not independently inspected.

Second shape, Dec 21, 2026: a merge queue rebased a PR whose commits were already in main. Nothing was left, the force push made head equal main, and GitHub closed it as unmerged (G-Eskayo/marvin issue 1820).

## Why existing tools miss it

- Branch protection and git-guard style hooks block force pushes by branch name, main and master. This push targets a feature branch, so they allow it.
- Secret-scanning pre-push guards read content for credentials, not branch topology.
- Server-side guard walls work, but they need a separate host and the only write credential.

tipcheck is local, read-only, and checks the one thing none of them check: what the new tip is, compared with the base and with the remote tip it replaces.

## Demo

```
sh fixtures/make-demo.sh /tmp/tipcheck-demo
python3 tipcheck.py check /tmp/tipcheck-demo --branch feature
```

```
tipcheck: will this push close its own PR?

  branch: feature
  tip: f6f3352 main moves on
  base: origin/main f6f3352
  remote tip: 1191b7d

  [CRITICAL] HEAD-EQUALS-BASE: The tip equals the base tip (origin/main). Pushing it makes the PR head match the base, and GitHub closes the PR. Restoring the branch afterwards cannot reopen it.
  [HIGH] COMMITS-DROPPED: 1 remote commit(s) are not in the new tip: add feature. After a clean rebase these may be rewritten equivalents; verify they were rewritten, not lost.
  [MEDIUM] FORCE-REQUIRED: The push is not a fast-forward of the remote tip 1191b7d and needs a force. A lease only checks the old sha, not the content.

VERDICT: BLOCK. Do not push, blocking flags: HEAD-EQUALS-BASE, COMMITS-DROPPED.
```

## What it checks

- `HEAD-EQUALS-BASE`: the tip is the base tip. The PR head would match its base.
- `NO-UNIQUE-COMMITS`: the tip is an ancestor of base, so the PR would be empty or closed.
- `TREE-EQUALS-BASE`: commits exist, but the diff versus base is empty.
- `REBASE-IN-PROGRESS`: a rebase is unfinished, so HEAD is not the result you think it is.
- `MERGE-IN-PROGRESS`: a merge is unfinished.
- `CHERRY-PICK-IN-PROGRESS`: a cherry-pick is unfinished.
- `REVERT-IN-PROGRESS`: a revert is unfinished.
- `COMMITS-DROPPED`: remote commits are missing from the new tip; reports the count and subjects. After a clean rebase these may be rewritten equivalents, so it says verify, not panic.
- `FORCE-REQUIRED`: the push is not a fast-forward of the remote tip.
- `DETACHED-HEAD`: HEAD is not on a branch.
- `DIRTY-TREE`: uncommitted changes in the working tree.
- `BASE-UNKNOWN`: no base branch could be found to compare against.

## Usage

```
python3 tipcheck.py check [path] [--branch NAME] [--base REF] [--remote NAME]
                               [--json] [--quiet] [--strict]
```

Exit codes:

- `0`: ok or warn
- `1`: block (or warn with `--strict`)
- `2`: usage error or not a repo

Base auto-detection order: `origin/main`, `origin/master`, `main`, `master`. Pass `--base` for stacked PRs.

### Hook mode for coding agents

`hook` reads Claude Code PreToolUse JSON, denies `git push` on BLOCK with the reasons, and fails open on its own errors.

`.claude/settings.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          { "type": "command", "command": "python3 /path/to/tipcheck.py hook" }
        ]
      }
    ]
  }
}
```

### Git pre-push mode

`pre-push` reads the standard hook stdin lines and exits 1 on BLOCK.

`.git/hooks/pre-push`:

```sh
#!/bin/sh
exec python3 /path/to/tipcheck.py pre-push
```

## Honest limits

- It reads local refs only, so a stale `origin/main` can mislead. Fetch first.
- It does not know your PR base unless you pass `--base`. Stacked PRs need it.
- `COMMITS-DROPPED` fires after legitimate rebases too, by design, as a verify prompt.
- It cannot stop a push made with `--no-verify` or from another machine.
- It is read-only: it never pushes, fetches, or changes refs.

## Tests

25 tests, stdlib only, run against real git repos in temp dirs:

```
python3 -m unittest discover -s tests -v
```

## Install

Single file. Copy `tipcheck.py` anywhere. Python 3 and git are required.

## License

MIT, see `LICENSE`.
