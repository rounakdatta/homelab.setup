#!/usr/bin/env bash
# Shows what this branch changes in the cluster: renders kubernetes/ here and where the branch left
# the other one, and compares the two. In CI it goes into the run's summary.
#   render-diff.sh origin/main
set -euo pipefail
cd "$(dirname "$0")/../.."
work=$(mktemp -d)
trap 'git worktree remove --force "$work/before"; rm -rf "$work"' EXIT
git worktree add --quiet --detach "$work/before" "$(git merge-base "$1" HEAD)"

# Both clusters, one after the other. (A folder that one side does not have yet renders as nothing.)
render() { for folder in kubernetes puffin; do [ ! -d "$1/$folder" ] || kustomize build --enable-helm "$1/$folder/"; done; }
render . > "$work/after.yaml" &
render "$work/before" > "$work/before.yaml"
wait $!

# A chart whose version moved without its files was fetched just now, and would be on every deploy.
if [ -n "$(git status --porcelain -- kubernetes/)" ]; then
  git status --short -- kubernetes/ | head
  echo "::error::a chart is not in the tree: run 'make charts' and commit the result"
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
