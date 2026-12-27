#!/usr/bin/env bash
# Shows what this branch changes in the cluster: renders kubernetes/ here and where the branch left
# the other one, and compares the two. In CI it goes into the run's summary.
#   render-diff.sh origin/main
set -euo pipefail
cd "$(dirname "$0")/../.."
work=$(mktemp -d)
trap 'git worktree remove --force "$work/before"; rm -rf "$work"' EXIT
git worktree add --quiet --detach "$work/before" "$(git merge-base "$1" HEAD)"

kustomize build --enable-helm kubernetes/ > "$work/after.yaml" &
kustomize build --enable-helm "$work/before/kubernetes/" > "$work/before.yaml"
wait $!

# A chart whose version moved without its files was fetched just now, and would be on every deploy.
if [ -n "$(git status --porcelain -- kubernetes/)" ]; then
  git status --short -- kubernetes/ | head
  echo "::error::a chart is not vendored: run 'kustomize build --enable-helm kubernetes/', commit kubernetes/**/charts/ and refresh the lock (charts-lock.py --write)"
  exit 1
fi

diff -U 6 --label before --label after "$work/before.yaml" "$work/after.yaml" > "$work/diff" || true
{
  if [ -s "$work/diff" ]; then
    echo "### In the cluster: $(grep -c '^+[^+]' "$work/diff") lines come, $(grep -c '^-[^-]' "$work/diff") go"
    echo '```diff'
    head -c 900000 "$work/diff"  # (a summary holds 1 MB)
    printf '\n%s\n' '```'
  else
    echo "### Nothing changes in the cluster"
  fi
} | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
