#!/usr/bin/env bash
# Compare the pinned Red Hat Hardened python builder digest in
# worker/Containerfile against the live Hummingbird catalog.
# Sets changed=true in $GITHUB_OUTPUT when the pin is stale and rewrites
# the Containerfile in place (the workflow turns that into a PR).
set -euo pipefail
CF="worker/Containerfile"
STREAM="$(grep -oE 'hi/python:[0-9]+\.[0-9]+\.[0-9]+-builder' "$CF" | head -1 | sed 's|hi/python:||; s|-builder||')"
CURRENT="$(grep -oE 'sha256:[a-f0-9]{64}' "$CF" | head -1)"
LATEST="$(curl -s --compressed "https://api-hummingbird.hummingbird-project.io/v1/images/python/tags" \
  | python3 -c '
import json, sys
d = json.load(sys.stdin)
stream = sys.argv[1]
for t in d["tags"]:
    if not t["superseded"] and t["variant"] == "builder" and t["canonical"].startswith(stream):
        print(t["digest"]); break
' "$STREAM")"
echo "stream=$STREAM current=$CURRENT latest=$LATEST"
changed=false
if [ -n "$LATEST" ] && [ "sha256:$LATEST" != "$CURRENT" ] && [ "$LATEST" != "$CURRENT" ]; then
  case "$LATEST" in sha256:*) DIGEST="$LATEST" ;; *) DIGEST="sha256:$LATEST" ;; esac
  if [ "$DIGEST" != "$CURRENT" ]; then
    sed -i "s|$CURRENT|$DIGEST|" "$CF"
    changed=true
  fi
fi
if [ -n "${GITHUB_OUTPUT:-}" ]; then echo "changed=$changed" >> "$GITHUB_OUTPUT"; fi
echo "changed=$changed"
