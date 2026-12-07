#!/bin/sh
# Assemble the factory disk and signed bundles inside the build VM.
set -eu
umask 077

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
work=${FUT_BUILD_DIR:-"$HOME/firmware-build"}
output=$work/output
keys=$work/keys
artifacts=$work/artifacts
mode=${1:-}
case "$mode" in
"") ;;
--health) artifacts=$work/health-artifacts ;;
--failure) artifacts=$work/failure-artifacts ;;
*) printf 'Usage: %s [--health|--failure]\n' "$0" >&2; exit 2 ;;
esac
export PATH="$output/host/bin:$PATH:/usr/sbin:/sbin"

if [ ! -f "$output/images/rootfs.tar" ] || [ ! -f "$output/images/u-boot.bin" ]; then
    printf 'Run scripts/build-image.sh before assembling the update.\n' >&2
    exit 1
fi
if [ -n "$mode" ] && ! grep -qx 'CONFIG_CAN_VCAN=y' \
    "$output/build/linux-6.18.7/.config"; then
    printf 'The guest kernel lacks virtual CAN. Run make linux-reconfigure in the Buildroot output and rebuild.\n' >&2
    exit 1
fi
mkdir -p "$keys" "$artifacts"
chmod 700 "$keys"
stage=$(mktemp -d "$work/assembly.XXXXXX")
trap 'rm -rf -- "$stage"' EXIT
trap 'exit 1' HUP INT TERM

generate_signer() {
    name=$1
    if [ -s "$keys/$name.key" ] && [ -s "$keys/$name.pem" ]; then
        return
    fi
    if [ -e "$keys/$name.key" ] || [ -e "$keys/$name.pem" ]; then
        printf 'Incomplete development keypair for %s in %s.\n' "$name" "$keys" >&2
        exit 1
    fi
    openssl req -x509 -newkey rsa:3072 -nodes -days 365 -sha256 \
        -subj "/CN=Firmware Update Tester $name development signer/" \
        -addext 'basicConstraints=critical,CA:TRUE' \
        -addext 'keyUsage=critical,digitalSignature,keyCertSign' \
        -keyout "$stage/$name.key" -out "$stage/$name.pem"
    mv "$stage/$name.key" "$stage/$name.pem" "$keys/"
}

make_rootfs() {
    release=$1
    label=$2
    uuid=$3
    mkdir "$stage/$label"
    fakeroot -- sh -eu -c '
        tar --numeric-owner -xf "$1/images/rootfs.tar" -C "$2/$3"
        install -D -m 0644 "$1/images/Image" "$2/$3/boot/Image"
        install -D -m 0644 "$4" "$2/$3/etc/rauc/development.pem"
        printf "%s\n" "$5" > "$2/$3/etc/firmware-release"
        if [ -n "$7" ]; then
            cp -a "$7/." "$2/$3/"
        fi
        mke2fs -q -t ext4 -F -m 0 -L "$3" -U "$6" -b 4096 \
            -O "^64bit,^metadata_csum_seed,^orphan_file" \
            -E lazy_itable_init=0,lazy_journal_init=0 -d "$2/$3" "$2/$3.ext4" 96M
    ' sh "$output" "$stage" "$label" "$keys/trusted.pem" "$release" "$uuid" "$4"
}

make_health_rootfs() {
    release=$1
    label=$2
    uuid=$3
    calibration=$4
    stall=$5
    recovery=$6
    binaries=$stage/$label-bin
    overlay=$stage/$label-overlay
    toolchain=$output/host/bin/aarch64-none-linux-gnu
    make -C "$root/device" BUILD="$binaries" CC="$toolchain-gcc" RELEASE="$release" STALL="$stall"
    "$toolchain-strip" --strip-unneeded "$binaries/fut-health" "$binaries/fut-app" "$binaries/fut-can-device"
    stat -c 'Guest binary %n %s bytes' "$binaries/fut-health" "$binaries/fut-app" "$binaries/fut-can-device"
    install -D -m 0755 "$binaries/fut-health" "$overlay/usr/sbin/fut-health"
    install -D -m 0755 "$binaries/fut-can-device" "$overlay/usr/bin/fut-can-device"
    install -D -m 0755 "$binaries/fut-app" "$overlay/usr/bin/fut-app"
    install -D -m 0755 "$root/device/S90fut-health" "$overlay/etc/init.d/S90fut-health"
    printf '%s\n' "$calibration" > "$overlay/etc/fut-calibration"
    if [ "$mode" = --failure ]; then
        install -D -m 0755 "$root/device/install-observer" "$overlay/usr/libexec/fut-install-observer"
        mkdir -p "$overlay/etc/rauc"
        cat "$root/buildroot/board/overlay/etc/rauc/system.conf" > "$overlay/etc/rauc/system.conf"
        printf '\n[handlers]\npre-install=/usr/libexec/fut-install-observer\n' \
            >> "$overlay/etc/rauc/system.conf"
    fi
    if [ "$recovery" = disabled ]; then
        # Test fixture that deliberately omits the reboot after a genuine health failure.
        sed -i -e 's/action=reboot/action=disabled/' -e 's|^    /sbin/reboot$|    exit 1|' \
            "$overlay/etc/init.d/S90fut-health"
    fi
    make_rootfs "$release" "$label" "$uuid" "$overlay"
}

make_partition() {
    label=$1
    size=$2
    tree=$3
    mke2fs -q -t ext4 -F -m 0 -L "$label" -b 4096 \
        -O "^64bit,^metadata_csum_seed,^orphan_file" \
        -E lazy_itable_init=0,lazy_journal_init=0 -d "$tree" "$stage/$label.ext4" "$size"
}

generate_signer trusted
if [ -n "$mode" ]; then
    make_health_rootfs 1.0.0 FUT_V1 f1500000-0000-4000-8000-000000000001 17 0 enabled
    make_health_rootfs 2.0.0 FUT_V2 f1500000-0000-4000-8000-000000000002 23 0 enabled
    make_health_rootfs 2.1.0 FUT_BAD f1500000-0000-4000-8000-000000000021 0 0 enabled
    make_health_rootfs 2.2.0 FUT_STALL f1500000-0000-4000-8000-000000000022 23 1 enabled
    make_health_rootfs 2.3.0 FUT_NOREBOOT f1500000-0000-4000-8000-000000000023 0 0 disabled
else
    generate_signer untrusted
    make_rootfs 1.0.0 FUT_V1 f1500000-0000-4000-8000-000000000001 ""
    make_rootfs 2.0.0 FUT_V2 f1500000-0000-4000-8000-000000000002 ""
fi

mkdir "$stage/boot" "$stage/empty" "$stage/bundle" "$stage/media"
"$output/build/uboot-2026.01/tools/mkimage" -A arm64 -T script -C none \
    -n 'Firmware Update Tester A/B boot' -d "$root/buildroot/board/boot.cmd" \
    "$stage/boot/boot.scr"
make_partition FUT_BOOT 16M "$stage/boot"
make_partition FUT_DATA 16M "$stage/empty"

# GPT addresses are in 512-byte sectors. Slot B starts empty.
truncate -s 226M "$stage/factory.img"
sgdisk --clear --disk-guid=f1500000-0000-4000-8100-000000000000 \
    --new=1:2048:34815 --change-name=1:BOOT \
    --partition-guid=1:f1500000-0000-4000-8100-000000000001 \
    --new=2:34816:231423 --change-name=2:ROOT_A \
    --partition-guid=2:f1500000-0000-4000-8100-000000000002 \
    --new=3:231424:428031 --change-name=3:ROOT_B \
    --partition-guid=3:f1500000-0000-4000-8100-000000000003 \
    --new=4:428032:460799 --change-name=4:DATA \
    --partition-guid=4:f1500000-0000-4000-8100-000000000004 \
    "$stage/factory.img"
dd if="$stage/FUT_BOOT.ext4" of="$stage/factory.img" bs=1M seek=1 conv=notrunc,sparse status=none
dd if="$stage/FUT_V1.ext4" of="$stage/factory.img" bs=1M seek=17 conv=notrunc,sparse status=none
dd if="$stage/FUT_DATA.ext4" of="$stage/factory.img" bs=1M seek=209 conv=notrunc,sparse status=none
sgdisk --verify "$stage/factory.img"

make_bundle() {
    release=$1
    label=$2
    signer=$3
    filename=$4
    mv "$stage/$label.ext4" "$stage/bundle/rootfs.ext4"
    cat > "$stage/bundle/manifest.raucm" <<EOF
[update]
compatible=firmware-test-qemu-aarch64
version=$release

[bundle]
format=verity

[image.rootfs]
filename=rootfs.ext4
EOF
    rauc --cert="$keys/$signer.pem" --key="$keys/$signer.key" \
        bundle "$stage/bundle" "$stage/media/$filename.raucb"
    rauc --keyring="$keys/$signer.pem" info "$stage/media/$filename.raucb"
}

if [ -n "$mode" ]; then
    if [ "$mode" = --failure ]; then
        python3 "$root/scripts/slot_evidence.py" "$stage/FUT_V2.ext4" "$stage/slot-evidence.json" --socketcan
    fi
    make_bundle 2.0.0 FUT_V2 trusted healthy
    make_bundle 2.1.0 FUT_BAD trusted startup-failure
    make_bundle 2.2.0 FUT_STALL trusted unresponsive
    make_bundle 2.3.0 FUT_NOREBOOT trusted missing-reboot
    if [ "$mode" = --failure ]; then
        cp "$stage/media/healthy.raucb" "$stage/media/corrupted.raucb"
        # Damage one byte in the verity-protected SquashFS, leaving the signature intact.
        printf '\000' | dd of="$stage/media/corrupted.raucb" bs=1 count=1 conv=notrunc status=none
    fi
else
    cp --reflink=auto --sparse=always "$stage/FUT_V2.ext4" "$stage/FUT_UNTRUSTED.ext4"
    make_bundle 2.0.0 FUT_V2 trusted trusted
    make_bundle 2.0.0 FUT_UNTRUSTED untrusted untrusted
fi
make_partition FUT_UPDATES 96M "$stage/media"
cp "$output/images/u-boot.bin" "$stage/u-boot.bin"
(
    cd "$stage"
    sha256sum factory.img FUT_UPDATES.ext4 u-boot.bin > SHA256SUMS
    if [ "$mode" = --failure ]; then
        sha256sum slot-evidence.json >> SHA256SUMS
    fi
)
mv "$stage/factory.img" "$stage/FUT_UPDATES.ext4" "$stage/u-boot.bin" \
    "$stage/SHA256SUMS" "$artifacts/"
if [ "$mode" = --failure ]; then
    mv "$stage/slot-evidence.json" "$artifacts/"
fi
printf 'Factory disk, U-Boot and update media are in %s\n' "$artifacts"
