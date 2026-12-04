#!/bin/sh
# Run as a normal user on an ARM64 or x86-64 Linux build host.
set -eu

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
work=${FUT_BUILD_DIR:-"$HOME/firmware-build"}
jobs=${JOBS:-4}
version=2026.02.3
sha=5a59e7501b0b4ec52c41f4bfa79412320e0b37eae5f719605a258e8d0c6fc7fb
archive=$work/buildroot-$version.tar.xz
source=$work/buildroot-$version

case "$(uname -sm)" in
    "Linux aarch64"|"Linux x86_64") ;;
    *) printf 'Run this script on ARM64 or x86-64 Linux.\n' >&2; exit 1 ;;
esac
if [ "$(id -u)" -eq 0 ]; then
    printf 'Run this script as a regular user.\n' >&2
    exit 1
fi
mkdir -p "$work"
if [ ! -f "$archive" ]; then
    curl --fail --location --retry 2 --output "$archive.part" \
        "https://buildroot.org/downloads/buildroot-$version.tar.xz"
    printf '%s  %s\n' "$sha" "$archive.part" | sha256sum -c
    mv "$archive.part" "$archive"
else
    printf '%s  %s\n' "$sha" "$archive" | sha256sum -c
fi
if [ ! -f "$source/Makefile" ]; then
    tar -xf "$archive" -C "$work"
fi

make -C "$source" O="$work/output" BR2_EXTERNAL="$root/buildroot" fut_qemu_aarch64_defconfig
make -C "$source" O="$work/output" BR2_DL_DIR="$work/downloads" -j"$jobs"
