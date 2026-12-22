#!/usr/bin/env bash
# Run one read-only gh request, retrying only a transient network failure.
#   gh_retry.sh [--output FILE] gh ...
# The caller verifies size and digest exactly as before, after this returns: wrong bytes
# are a finding, never a reason to ask again. --output rewrites FILE on every attempt;
# without it stdout is released only after success, so no attempt leaks a partial body.
set -euo pipefail

output=""
if [ "${1:-}" = --output ]; then output=${2:?output file is required}; shift 2; fi
[ "$#" -gt 0 ] || { echo "usage: $0 [--output FILE] gh ..." >&2; exit 2; }
if [ "${2:-} ${3:-}" = "release download" ] && [[ " $* " != *" --clobber "* ]]; then
  echo "::error::a retried gh release download needs --clobber to replace a partial file" >&2
  exit 2
fi

work="$(mktemp -d "${RUNNER_TEMP:-/tmp}/gh-retry.XXXXXX")"
trap 'rm -rf "$work"' EXIT
err="$work/stderr"
max_attempts=3

transient_error() {
  # A refusal is final whatever else the message says.
  ! grep -qE 'HTTP (401|403|404)' "$1" &&
    grep -qE 'HTTP (408|429|5[0-9][0-9])|TLS handshake timeout|i/o timeout|Client\.Timeout|context deadline exceeded|timed out|connection reset|connection refused|broken pipe|unexpected EOF|: EOF$|no such host|temporary failure in name resolution|server misbehaving|stream error|http2: ' "$1"
}

for ((attempt=1; ; attempt++)); do
  rc=0
  "$@" > "${output:-$work/stdout}" 2> "$err" || rc=$?
  cat "$err" >&2
  if [ "$rc" -eq 0 ]; then
    [ -n "$output" ] || cat "$work/stdout"
    exit 0
  fi
  [ -z "$output" ] || rm -f "$output"
  if [ "$attempt" -eq "$max_attempts" ] || ! transient_error "$err"; then exit "$rc"; fi
  echo "::warning::GitHub download attempt $attempt/$max_attempts failed on the network; retrying" >&2
  sleep $((10 * attempt))
done
