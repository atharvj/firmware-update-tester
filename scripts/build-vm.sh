#!/bin/sh
# Start an isolated Debian ARM64 build VM on Apple Silicon.
set -eu

root=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
vm=$root/.work/build-vm
base=$vm/debian-13-genericcloud-arm64.qcow2
url=https://cloud.debian.org/images/cloud/trixie/20261130-2678/debian-13-genericcloud-arm64-20261130-2678.qcow2
sha=8254d49dc756d25f7b0f4cf867eeef535882603734e8db258670da42e29cc58dc0c0b72792ae4be26a64aa75d9be80c608cba7e5928822f36394ea2b5ae7a050
port=${BUILD_VM_PORT:-22282}

ssh_vm() {
    ssh -F /dev/null -i "$vm/id_ed25519" -p "$port" \
        -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=5 \
        -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$vm/known_hosts" \
        builder@127.0.0.1 "$@"
}

case "${1:-}" in
start)
    umask 077
    mkdir -p "$vm/seed"
    qemu=${QEMU:-qemu-system-aarch64}
    qemu_img=${QEMU_IMG:-qemu-img}
    firmware=${QEMU_EFI:-/opt/homebrew/share/qemu/edk2-aarch64-code.fd}
    if [ ! -r "$firmware" ]; then
        printf 'Set QEMU_EFI to the QEMU edk2-aarch64-code.fd file.\n' >&2
        exit 1
    fi
    if [ ! -e "$vm/builder.qcow2" ]; then
        available=$(df -Pk "$vm" | awk 'NR == 2 {print $4}')
        if [ "$available" -lt 10485760 ]; then
            printf 'At least 10 GiB of host disk space is required for the builder.\n' >&2
            exit 1
        fi
        if [ ! -f "$base" ]; then
            curl --fail --location --retry 2 --output "$base.part" "$url"
            printf '%s  %s\n' "$sha" "$base.part" | shasum -a 512 -c
            mv "$base.part" "$base"
        else
            printf '%s  %s\n' "$sha" "$base" | shasum -a 512 -c
        fi
        "$qemu_img" create -f qcow2 -F qcow2 -b "$base" "$vm/builder.qcow2" 12G
    fi
    if [ ! -f "$vm/id_ed25519" ]; then
        ssh-keygen -q -N '' -t ed25519 -C firmware-test-builder -f "$vm/id_ed25519"
    fi
    if [ ! -f "$vm/seed.iso" ]; then
        cat > "$vm/seed/meta-data" <<'EOF'
instance-id: firmware-test-builder
local-hostname: firmware-test-builder
EOF
        cat > "$vm/seed/user-data" <<EOF
#cloud-config
users:
  - name: builder
    shell: /bin/bash
    lock_passwd: true
    sudo: ALL=(ALL) NOPASSWD:ALL
    ssh_authorized_keys:
      - $(cat "$vm/id_ed25519.pub")
ssh_pwauth: false
EOF
        hdiutil makehybrid -quiet -iso -joliet -default-volume-name cidata \
            -o "$vm/seed.iso" "$vm/seed"
    fi
    "$qemu" -machine virt -accel hvf -cpu host -m 4096 -smp 4 \
        -bios "$firmware" -drive "if=virtio,format=qcow2,file=$vm/builder.qcow2" \
        -drive "if=virtio,format=raw,readonly=on,file=$vm/seed.iso" \
        -nic "user,model=virtio-net-pci,hostfwd=tcp:127.0.0.1:$port-:22" \
        -display none -monitor none -serial "file:$vm/serial.log" \
        -pidfile "$vm/qemu.pid" -daemonize
    printf 'Builder launched. Serial log is %s/serial.log\n' "$vm"
    ;;
ssh)
    shift
    ssh_vm "$@"
    ;;
stop)
    ssh_vm sudo poweroff
    ;;
*)
    printf 'Usage: %s {start|ssh [command]|stop}\n' "$0" >&2
    exit 2
    ;;
esac
