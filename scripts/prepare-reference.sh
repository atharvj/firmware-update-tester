#!/usr/bin/env bash
# Build both reference fixture sets, then copy only the files the runner needs.
set -euo pipefail

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
destination=${1:?output directory required}
mkdir "$destination/update" "$destination/signature"
cd "$root"

if [[ $(uname -s) == Linux ]]; then
    export FUT_BUILD_DIR=${FUT_BUILD_DIR:-"$root/.work/reference-build"}
    scripts/build-image.sh
    scripts/assemble-update.sh --failure
    scripts/assemble-update.sh
    cp --sparse=always "$FUT_BUILD_DIR/failure-artifacts/"{factory.img,FUT_UPDATES.ext4,u-boot.bin,SHA256SUMS,slot-evidence.json} \
        "$destination/update/"
    cp --sparse=always "$FUT_BUILD_DIR/artifacts/"{factory.img,FUT_UPDATES.ext4,u-boot.bin,SHA256SUMS} \
        "$destination/signature/"
    exit
fi

if [[ $(uname -s) != Darwin || $(uname -m) != arm64 ]]; then
    printf 'Build the reference images on Apple Silicon macOS or ARM64/x86-64 Linux.\n' >&2
    exit 1
fi

builder=scripts/build-vm.sh
started=0
trap 'if (( started )); then "$builder" stop || printf "Builder is still running. Use scripts/build-vm.sh stop.\n" >&2; fi' EXIT
if ! "$builder" ssh true 2>/dev/null; then
    QEMU=${FUT_QEMU:-${QEMU:-qemu-system-aarch64}} "$builder" start
    started=1
fi
for ((attempt=0; attempt<24; attempt++)); do
    if "$builder" ssh true 2>/dev/null; then break; fi
    sleep 3
done
"$builder" ssh 'sudo cloud-init status --wait >/dev/null && mkdir -p "$HOME/fut"'

# Keep the build dependencies inside the VM and skip the package mirrors on cached builds.
"$builder" ssh '
    set -- build-essential bc bison flex rsync file cpio unzip wget curl git libssl-dev xz-utils zstd \
        python3 python3-setuptools patch diffutils gnupg ca-certificates e2fsprogs gdisk u-boot-tools openssl
    if ! dpkg -s "$@" >/dev/null 2>&1; then
        sudo apt-get update && sudo apt-get install -y --no-install-recommends "$@"
    fi
'
tar -cf - buildroot device scripts/build-image.sh scripts/assemble-update.sh scripts/slot_evidence.py |
    "$builder" ssh 'tar -xf - -C "$HOME/fut"'
"$builder" ssh 'cd "$HOME/fut" && scripts/build-image.sh && scripts/assemble-update.sh --failure && scripts/assemble-update.sh'
"$builder" ssh 'tar -cSf - -C "$HOME/firmware-build/failure-artifacts" factory.img FUT_UPDATES.ext4 u-boot.bin SHA256SUMS slot-evidence.json' |
    bsdtar -xf - -C "$destination/update"
"$builder" ssh 'tar -cSf - -C "$HOME/firmware-build/artifacts" factory.img FUT_UPDATES.ext4 u-boot.bin SHA256SUMS' |
    bsdtar -xf - -C "$destination/signature"
