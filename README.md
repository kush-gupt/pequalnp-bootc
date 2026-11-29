# pequalnp-bootc

A locked-down, reproducible worker for the
[P vs NP proof effort](https://pequalnp.com): an AI agent proves Lean 4
units from `open-goat/pequalnp-proofs` inside a rootless container,
inside a dedicated VM whose entire OS is a
[bootc](https://bootc-dev.github.io/) image built from this repo.

## Why this shape

The workload runs third-party task code (`tools/pnp.sh` from the proofs
repo, plus whatever a proof needs). The design assumes that code could
be compromised and layers the blast radius down:

1. **Worker container** (`worker/`) — built on a Red Hat Hardened Image
   (`hi/python` builder variant, pinned by digest), rootless, non-root
   UID, read-only rootfs, all capabilities dropped, no-new-privileges,
   CPU/memory/PID caps, seccomp on. Two run modes:
   - `offline` (default, the long proving/build phase): `--network none`,
     no GitHub credential in the container at all.
   - `online` (minutes, for `next`/`submit`): network on, and the only
     credential is a fine-grained GitHub PAT scoped to the proofs fork
     alone, injected from a file at launch and never stored in the
     container's writable volume.
2. **bootc VM** (`bootc/`) — the host OS is an image, not a snowflake:
   nftables egress allowlist with default drop (only GitHub,
   pequalnp.com, the Lean/Mathlib cache, GHCR, and the Red Hat registry,
   resolved through a filtering local DNS resolver that answers nothing
   else), so even the online mode cannot reach the LAN, a tailnet, or
   arbitrary internet hosts. Upgrades are `bootc upgrade` to a new
   image digest; the auto-update timer is enabled. Rollback is
   `bootc rollback`.
3. **CI** (`.github/workflows/`) — GitHub Actions lints everything,
   builds and publishes both images to GHCR on every merge and weekly,
   watches the pinned base digests and opens a PR when they move, and
   can build a generic qcow2 artifact on demand.

## What is NOT in this repo

No SSH keys (the deploy step injects the operator key into the disk
image with a gitignored bootc-image-builder config), no tokens (the PAT
is written into the running VM only), no hostnames, addresses, or
account details of any real deployment.

## Layout

- `worker/` — sandbox image + `exec-in.sh` / `run.sh` (offline/online)
- `bootc/` — host OS Containerfile and rootfs overlay (firewall,
  resolver, systemd units, first-boot worker image pull)
- `deploy/` — libvirt deployment script + bib config template
- `scripts/check-pins.sh` — base-image pin watcher used by CI

## Deploy sketch

1. Merge to `main`; CI publishes `ghcr.io/<owner>/pequalnp-bootc` and
   `ghcr.io/<owner>/pequalnp-worker`.
2. `cp deploy/bib-config.toml.example deploy/bib-config.toml`, add your
   public key, run `deploy/deploy-vm.sh` on the virtualization host.
3. In the VM: create a fine-grained PAT (only the proofs fork; Contents
   and Pull requests read/write), save it as `~/pequalnp/gh-pat`
   (mode 600), set the container git identity to your GitHub noreply
   address, then inside the worker container:
   `gh repo fork open-goat/pequalnp-proofs --clone`,
   `tools/pnp.sh setup`, `tools/pnp.sh next`.
