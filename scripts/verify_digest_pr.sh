#!/usr/bin/env bash
# Guard for pull requests that are merged without a human review (Digestabot).
#
#   scripts/verify_digest_pr.sh <base-sha> <head-sha>
#
# Passes only if the diff changes nothing but the sha256 digest on FROM lines in the
# Dockerfile: same image, same tag, one digest replaced by another. Anything else fails.
set -euo pipefail

base="${1:?base sha}"
head="${2:?head sha}"
[[ "$base" =~ ^[0-9a-f]{40}$ && "$head" =~ ^[0-9a-f]{40}$ ]] || { echo "::error::Invalid SHA"; exit 1; }

files="$(git diff --name-only "$base" "$head")"
if [[ "$files" != "Dockerfile" ]]; then
  echo "::error::A digest pull request may only change the Dockerfile. Changed files:"
  echo "$files"
  exit 1
fi

# Changed lines only, without the diff headers.
removed="$(git diff --unified=0 "$base" "$head" -- Dockerfile | grep -E '^-' | grep -vE '^---' | sed 's/^-//')"
added="$(git diff --unified=0 "$base" "$head" -- Dockerfile | grep -E '^\+' | grep -vE '^\+\+\+' | sed 's/^+//')"

from_re='^FROM [a-z0-9./_-]+:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}( AS [A-Za-z0-9_-]+)?$'
check_lines() {
  local line
  while IFS= read -r line; do
    [[ -z "$line" ]] && continue
    [[ "$line" =~ $from_re ]] || { echo "::error::Not a pinned FROM line: $line"; return 1; }
  done <<< "$1"
}
check_lines "$removed"
check_lines "$added"

# With the digests removed, the before and after lines must be identical.
strip() { sed -E 's/@sha256:[0-9a-f]{64}/@sha256:DIGEST/'; }
if [[ "$(strip <<< "$removed")" != "$(strip <<< "$added")" ]]; then
  echo "::error::The FROM lines differ in more than the digest (image, tag or stage name changed)"
  diff <(strip <<< "$removed") <(strip <<< "$added") || true
  exit 1
fi
if [[ -z "$added" ]]; then
  echo "::error::No digest change found"
  exit 1
fi

echo "Only digests on FROM lines changed:"
while IFS= read -r line; do echo "  - $line"; done <<< "$removed"
while IFS= read -r line; do echo "  + $line"; done <<< "$added"
