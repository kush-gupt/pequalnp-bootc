#!/usr/bin/env bash
# Build the qcow2 locally from the published bootc image (with the
# private bib config that injects the operator SSH key), then create or
# replace the libvirt VM. Run on the virtualization host.
set -euo pipefail
cd "$(dirname "$0")/.."
IMAGE="${PEQUALNP_BOOTC_IMAGE:-ghcr.io/kush-gupt/pequalnp-bootc:latest}"
VM="${PEQUALNP_VM:-pequalnp}"
[ -f deploy/bib-config.toml ] || { echo "deploy/bib-config.toml missing (copy the .example and add your public key)" >&2; exit 1; }

mkdir -p output
podman run --rm --privileged \
  --security-opt label=type:unconfined_t \
  -v "$PWD/output:/output" \
  -v "$PWD/deploy/bib-config.toml:/config.toml:ro" \
  -v /var/lib/containers/storage:/var/lib/containers/storage \
  quay.io/centos-bootc/bootc-image-builder:latest \
  --type qcow2 --rootfs xfs --config /config.toml "$IMAGE"

virsh -c qemu:///system vol-create-as images "$VM.qcow2" 80G --format qcow2 2>/dev/null || true
virsh -c qemu:///system vol-upload --pool images "$VM.qcow2" output/qcow2/disk.qcow2
virt-install --connect qemu:///system --name "$VM" --memory 32768 --vcpus 16 \
  --import --disk "vol=images/$VM.qcow2,format=qcow2,bus=virtio" \
  --os-variant fedora43 --network network=default,model=virtio \
  --graphics none --noautoconsole
echo "VM $VM created from $IMAGE. After first boot, write the GitHub PAT"
echo "into ~/pequalnp/gh-pat (mode 600) inside the VM, then run setup."
