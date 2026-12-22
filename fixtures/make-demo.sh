#!/bin/sh
# Builds the demo repo: a feature branch whose tip was reset to main,
# the shape of a failed rebase followed by a force push.
set -eu
DIR="${1:-/tmp/tipcheck-demo}"
rm -rf "$DIR"
mkdir -p "$DIR"
cd "$DIR"
export GIT_AUTHOR_DATE="2026-12-22T10:00:00Z"
export GIT_COMMITTER_DATE="2026-12-22T10:00:00Z"
git init -q -b main
git config user.email demo@example.com
git config user.name Demo
echo app > app.txt
git add .
git commit -qm "base app"
git checkout -qb feature
echo feature >> app.txt
git add .
git commit -qm "add feature"
git checkout -q main
echo mainwork >> app.txt
git add .
git commit -qm "main moves on"
git checkout -q feature
git update-ref refs/remotes/origin/feature HEAD
git update-ref refs/remotes/origin/main main
git reset -q --hard origin/main
echo "demo repo ready at $DIR"
