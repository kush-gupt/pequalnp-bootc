#!/usr/bin/env bash
# Interactive shell in the pequalnp container on Bluefin.
# Usage: ./run.sh offline   (default: no network, no credential — for work)
#        ./run.sh online    (network + injected GH_TOKEN — for next/submit)
# Non-interactive work should use exec-in.sh, which has the same two modes.
set -euo pipefail
MODE="${1:-offline}"
WORK="$HOME/pequalnp/work"
mkdir -p "$WORK/repo"
# shellcheck disable=SC2054 # commas below are podman option syntax (keep-id:uid=...,gid=...), not array separators
COMMON=(--rm -it --name pequalnp --userns keep-id:uid=65532,gid=65532
  --user 65532 --cap-drop ALL --security-opt no-new-privileges --read-only
  --tmpfs /tmp:rw,size=4g --memory 24g --cpus 16 --pids-limit 4096
  --ulimit core=0 -e PNP_MODEL="${PNP_MODEL:-muse-wonder}")
case "$MODE" in
  offline)
    exec podman run "${COMMON[@]}" --network none -e HOME=/tmp/home \
      -v "$WORK/repo:/work:Z" -w /work/pequalnp-proofs \
      localhost/pequalnp:4.36.0 bash ;;
  online)
    TOKEN="$(cat "$HOME/pequalnp/gh-pat")"
    exec podman run "${COMMON[@]}" -e GH_TOKEN="$TOKEN" \
      -v "$WORK:/work:Z" -w /work/repo/pequalnp-proofs \
      localhost/pequalnp:4.36.0 bash ;;
  *) echo "usage: $0 offline|online" >&2; exit 2 ;;
esac
