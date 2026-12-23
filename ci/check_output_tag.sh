#!/usr/bin/env bash
# Fail before any heavy work when this attempt's output pointer tag already belongs to
# another run. linker-output-<request>-<attempt> is the tag the waiting build derives,
# and it carries no run id: a recovery dispatched after the original relink of the same
# request had already published starts again at attempt 1, computes everything, and can
# then only fail at the immutable pointer (47391039515 -> 47540667677).
set -euo pipefail

request=${1:?relink request id is required}
attempt=${2:?run attempt is required}
[[ "$request" =~ ^[0-9a-f]{64}$ ]] || { echo "::error::relink_request_id must always be 64-hex"; exit 1; }
[[ "$attempt" =~ ^[1-9][0-9]*$ ]] || { echo "::error::run attempt must be a positive integer"; exit 1; }
tag="linker-output-$request-$attempt"
work="$(mktemp -d "$RUNNER_TEMP/output-tag.XXXXXX")"
trap 'rm -rf "$work"' EXIT

if ! gh api "repos/$GITHUB_REPOSITORY/releases/tags/$tag" > "$work/release.json" 2> "$work/err"; then
  if grep -q 'HTTP 404' "$work/err"; then
    echo "output pointer tag is free: $tag"
  else
    # Not evidence either way; the publisher still refuses a conflicting pointer.
    cat "$work/err" >&2
    echo "::warning::could not check whether $tag is already published; continuing"
  fi
  exit 0
fi
# publish_release_handoff.sh adopts an empty release on this very commit, nothing else.
if jq -e --arg sha "$GITHUB_SHA" '.target_commitish == $sha and (.assets | length) == 0' \
    "$work/release.json" > /dev/null; then
  echo "output pointer tag is reserved for this commit and still empty: $tag"
  exit 0
fi
echo "::error::$tag was already published by another run of this request, so this attempt could never publish its result. Re-run this same workflow run: attempt $((attempt + 1)) uses its own tag. Do not dispatch another recovery, it would start at attempt 1 again."
exit 1
