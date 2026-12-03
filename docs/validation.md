# Validation

## ARM64 Linux boot and serial smoke test

Validated on December 3, 2026 with an Apple M2 Pro, macOS 27.2.1 (26B131), QEMU 11.1.4 ARM64, and Python 3.10.0. Each run used QEMU `virt`, one vCPU, 256 MiB guest RAM, and the PL011 console. The guest reported Linux `6.18.60-0-virt` on `aarch64`.

The HVF run downloaded and verified `alpine-virt-3.24.4-aarch64.iso` (93,464,576 bytes). The TCG run verified and reused the cache. [Pinned Alpine checksum](https://dl-cdn.alpinelinux.org/alpine/v3.24/releases/aarch64/alpine-virt-3.24.4-aarch64.iso.sha256)

| Accelerator | CPU model | QEMU launch to verified exit | Result |
| --- | --- | ---: | --- |
| HVF | host | 1.280 s | Valid reply, Linux power-down, exit 0 |
| TCG | cortex-a57 | 2.595 s | Valid reply, Linux power-down, exit 0 |

Each timing is from one smoke run and excludes image preparation. The test has been validated on Apple Silicon macOS. Linux host and CI validation are pending.

The HVF run produced the following serial output.

```text
[    0.000000] Linux version 6.18.60-0-virt (buildozer@build-3-24-aarch64) (cc (Alpine 15.2.0) 15.2.0, GNU ld (GNU Binutils) 2.45.1) #1-Alpine SMP PREEMPT_DYNAMIC 2026-11-01 07:26:31
FUT_READY
FUT_REPLY 13fb206bef49c50dd2bebb9784f9976c Linux aarch64 6.18.60-0-virt 577fd31d-99ba-455b-bbb1-071e94538bae
[    0.238807] reboot: Power down
```

Run these commands from the repository root after installing QEMU.

```sh
qemu-system-aarch64 --version
qemu-system-aarch64 -accel help
python3 scripts/boot-smoke.py --accel hvf
python3 scripts/boot-smoke.py --accel tcg
shasum -a 256 .work/images/alpine-virt-3.24.4-aarch64.iso
```

## Negative controls

Both controls booted a TCG guest to `FUT_READY`. A modified nonce produced a reply-validation failure. A guest that went silent exceeded the deadline. Both runs exited with status 1 and left no test QEMU process running.

After a successful boot has populated the main cache, reproduce with a disposable copy of the scripts.

```sh
set -eu
qemu=$(command -v qemu-system-aarch64)
control=$(mktemp -d "$PWD/.work/control.XXXXXX")
mkdir -p "$control/scripts" "$control/images/alpine" "$control/.work"
cp -p scripts/boot-smoke.py "$control/scripts/"
ln -s "$PWD/.work/images" "$control/.work/images"

sed 's/"\$challenge"/"wrong-\$challenge"/' images/alpine/smoke-init \
  > "$control/images/alpine/smoke-init"
chmod +x "$control/images/alpine/smoke-init"
status=0
python3 "$control/scripts/boot-smoke.py" --qemu "$qemu" \
  > "$control/wrong-reply.log" 2>&1 || status=$?
test "$status" -eq 1
grep 'Unexpected serial reply: FUT_REPLY wrong-' "$control/wrong-reply.log"

sed '/^IFS= read -r challenge/a\
busybox sleep 60
' images/alpine/smoke-init > "$control/images/alpine/smoke-init"
status=0
python3 "$control/scripts/boot-smoke.py" --qemu "$qemu" --timeout 8 \
  > "$control/timeout.log" 2>&1 || status=$?
test "$status" -eq 1
grep 'Guest exceeded the 8s deadline' "$control/timeout.log"

status=0
pgrep -f "qemu-system-aarch64.*/${control##*/}/" >/dev/null || status=$?
test "$status" -eq 1
```
