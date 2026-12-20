#!/usr/bin/env bash
# Exit 0 only for a locally eligible, remotely verified release; 10 means repack.
# Other errors (including a corrupt committed pointer) remain fatal to the caller.
set -euo pipefail

plan=${1:?plan is required}
sefaria_tag=${2:?Sefaria tag is required}
fingerprint=${3:?engine fingerprint is required}
: "${RUN_DIR:?run directory is required}"
: "${GITHUB_REPOSITORY:?repository is required}"
candidate="$RUN_DIR/reuse.json"
remote="$RUN_DIR/reuse-release.json"
rm -f "$candidate" "$remote"

# All local gates run before touching the API, including the empty-delta check.
python3 ci/reuse_release.py candidate --plan "$plan" --meta meta.json \
  --published baseline/published_release.json --sefaria-tag "$sefaria_tag" \
  --engine-fingerprint "$fingerprint" --output "$candidate"

tag=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["release_tag"])' "$candidate")
if ! gh api "repos/$GITHUB_REPOSITORY/releases/tags/$tag" > "$remote"; then
  echo "reuse: no (published release unavailable; using the full publication path)"
  rm -f "$candidate" "$remote"
  exit 10
fi
if ! python3 ci/reuse_release.py verify --reuse "$candidate" --release-json "$remote"; then
  echo "reuse: no (published release differs; using the full publication path)"
  rm -f "$candidate" "$remote"
  exit 10
fi
