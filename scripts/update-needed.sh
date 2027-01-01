#!/usr/bin/env bash
# Say whether a caller's checks would change with the newest commit here: prints true or false.
# usage: update-needed.sh <owner/repository>   Needs GH_TOKEN, and this repository's whole history.
set -euo pipefail

# What a caller runs besides the workflow files it names.
shared=(ci_workflows scripts/workflow-glue.sh requirements pyproject.toml)
text=$(gh api "repos/$1/contents/.github/workflows/ci.yml" --jq '.content | gsub("\\n"; "") | @base64d')
pins=$(grep -oE 'uses: sh4i-yurei/ci-workflows/[^ @]+@[0-9a-f]{40}' <<< "$text" | sort -u)
needed=false
while read -r _ pin; do
  file=${pin#sh4i-yurei/ci-workflows/}
  commit=${file#*@}
  git cat-file -e "$commit^{commit}"
  git diff --quiet "$commit" HEAD -- "${file%@*}" "${shared[@]}" || needed=true
done <<< "$pins"
echo "$needed"
