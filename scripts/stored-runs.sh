#!/usr/bin/env bash
# Lay out a caller's newest stored mutation results the way `ci_workflows preview` reads them.
# usage: stored-runs.sh <owner/repository> <folder>   Needs GH_TOKEN with read access to Actions.
set -euo pipefail

repository=$1
mkdir -p "$2"
folder=$(cd "$2" && pwd -P)
wanted=2
found=0
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# Only runs of the repository's own branches: a fork's pull request could store anything.
runs=$(gh api "repos/$repository/actions/workflows/ci.yml/runs?status=success&per_page=100" \
  --jq '.workflow_runs[] | select(.head_repository.full_name == .repository.full_name) | "\(.id) \(.head_sha)"')
while read -r id sha; do
  [[ -n $id ]] || continue
  names=$(gh api "repos/$repository/actions/runs/$id/artifacts?per_page=100" \
    --jq '.artifacts[] | select(.expired | not) | .name')
  grep -qx 'mutation\.python\.plan' <<< "$names" || continue
  grep -q '^mutation\.python\.shard\.' <<< "$names" || continue
  run="$folder/$id"
  mkdir -p "$run/tree" "$run/shards" "$work/$id"
  gh run download "$id" --repo "$repository" --name mutation.python.plan --dir "$work/$id/plan"
  gh run download "$id" --repo "$repository" --pattern 'mutation.python.shard.*' --dir "$work/$id/shards"
  gh api "repos/$repository/tarball/$sha" > "$work/$id/tree.tgz"
  tar -xzf "$work/$id/tree.tgz" -C "$run/tree" --strip-components=1
  for shard in "$work/$id/shards"/*/; do cp -R "$shard". "$run/shards/"; done
  cp "$work/$id/plan/mutation-plan.json" "$run/plan.json"
  echo "stored run $id at $sha"
  found=$((found + 1))
  [[ $found -lt $wanted ]] || break
done <<< "$runs"
echo "$found stored runs of $repository"
