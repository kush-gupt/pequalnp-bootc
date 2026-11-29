#!/usr/bin/env bash
# Run a command in the pequalnp container on Bluefin, in one of two modes.
#
#   exec-in.sh offline '<cmd>'   DEFAULT, for check/build/prove work (the
#                                long phase): --network none, no GitHub
#                                credential mounted or in the environment,
#                                HOME is throwaway tmpfs. A compromised
#                                process here can only burn capped CPU and
#                                write to the repo volume. It cannot reach
#                                the internet, the LAN, the tailnet, or any
#                                credential.
#   exec-in.sh online  '<cmd>'   For next/beat/submit only (short runs):
#                                network on, GH_TOKEN injected from the
#                                host's gh login at invocation time and
#                                never written into the volume. The token
#                                is the host OAuth token (repo+workflow
#                                scopes) until Kush replaces it with a
#                                fine-grained PAT scoped to the fork only.
#
# Both modes: rootless, UID 65532 via keep-id, read-only rootfs,
# cap-drop ALL, no-new-privileges, no published ports, memory/CPU/PID caps.
set -euo pipefail
MODE="${1:?mode: offline|online}"
CMD="${2:?command}"
WORK="$HOME/pequalnp/work"
mkdir -p "$WORK/repo"

# shellcheck disable=SC2054 # commas below are podman option syntax (keep-id:uid=...,gid=...), not array separators
COMMON=(--rm --userns keep-id:uid=65532,gid=65532 --user 65532
  --cap-drop ALL --security-opt no-new-privileges --read-only
  --tmpfs /tmp:rw,size=4g --memory 24g --cpus 16 --pids-limit 4096
  --ulimit core=0 -e PNP_MODEL="${PNP_MODEL:-muse-wonder}")

case "$MODE" in
  offline)
    exec podman run "${COMMON[@]}" --network none \
      -e HOME=/tmp/home \
      -v "$WORK/repo:/work:Z" -w /work/pequalnp-proofs \
      localhost/pequalnp:4.36.0 bash -c "$CMD"
    ;;
  online)
    TOKEN="$(cat "$HOME/pequalnp/gh-pat")"
    exec podman run "${COMMON[@]}" \
      -e GH_TOKEN="$TOKEN" \
      -v "$WORK:/work:Z" -w /work/repo/pequalnp-proofs \
      localhost/pequalnp:4.36.0 bash -c "$CMD"
    ;;
  *) echo "unknown mode: $MODE (offline|online)" >&2; exit 2 ;;
esac
