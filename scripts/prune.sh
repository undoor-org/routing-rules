#!/usr/bin/env bash
# prune.sh [days] - deletes the releases, and their tags, that are older than
# `days` (30). The latest release always stays, however old it is.
set -euo pipefail
days=${1:-30}
latest=$(gh release view --json tagName --jq .tagName)
[ -n "$latest" ]
gh release list --limit 200 --json tagName,publishedAt --jq \
  ".[] | select((.publishedAt | fromdateiso8601) < (now - $days * 86400)) | .tagName" |
  while read -r tag; do
    # Only the dated releases this workflow makes.
    if [ "$tag" = "$latest" ] || ! [[ $tag =~ ^[0-9]{12}$ ]]; then continue; fi
    echo "delete $tag"
    [ -n "${DRY_RUN:-}" ] || gh release delete "$tag" --yes --cleanup-tag </dev/null
  done
