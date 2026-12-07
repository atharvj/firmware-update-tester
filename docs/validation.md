# Validation

## ARM64 Linux boot and serial smoke test

Validated on December 3, 2026 with an Apple M2 Pro, macOS 27.2.1 (26B131), QEMU 11.1.4 ARM64, and Python 3.10.0. Each run used QEMU `virt`, one vCPU, 256 MiB guest RAM, and the PL011 console. The guest reported Linux `6.18.60-0-virt` on `aarch64`.

The HVF run downloaded and verified `alpine-virt-3.24.4-aarch64.iso` (93,464,576 bytes). The TCG run verified and reused the cache. [Pinned Alpine checksum](https://dl-cdn.alpinelinux.org/alpine/v3.24/releases/aarch64/alpine-virt-3.24.4-aarch64.iso.sha256)

| Accelerator | CPU model | QEMU launch to verified exit | Result |
| --- | --- | ---: | --- |
| HVF | host | 1.280 s | Valid reply, Linux power-down, exit 0 |
| TCG | cortex-a57 | 2.595 s | Valid reply, Linux power-down, exit 0 |

Each timing is from one smoke run and excludes image preparation. The same smoke test also completed on hosted Ubuntu Linux using TCG.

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

## Signed A/B update and boot state

On December 3, 2026, QEMU 11.1.4 ran the Buildroot guest under TCG on the Apple M2 Pro. The guest used one vCPU, 512 MiB RAM, Linux 6.18.7, U-Boot 2026.01, and RAUC 1.15.2. The complete update test passed in 21.378 seconds and again in 21.70 seconds after the build VM was shut down. These times exclude the build and artifact transfer. [Build and test commands](build-and-test.md)

| Step | Observed result |
| --- | --- |
| Factory boot | U-Boot attempted A and saved `BOOT_A_LEFT=2`. Linux mounted `/dev/vda2` (`ROOT_A`) and reported release `1.0.0`. |
| Untrusted bundle | RAUC exited 1 with `signature verification failed: Verify error: self-signed certificate`. The raw SHA-256 of slot B, boot order, and attempt counts matched the pre-install snapshot. |
| Shutdown and new QEMU process | U-Boot loaded the Linux-written flash variable and decremented A's count to 1. Linux mounted A again, reported `1.0.0`, and read the marker from the shared data partition. |
| Trusted bundle | RAUC verified the inline signature and installed successfully with exit 0. Linux observed `BOOT_ORDER=B A`, `BOOT_A_LEFT=3`, and `BOOT_B_LEFT=3`. |
| Linux reboot | The U-Boot banner returned in the same QEMU session and selected B. Linux mounted `/dev/vda3` (`ROOT_B`) with a new boot ID, reported release `2.0.0`, and read the shared data marker. RAUC reported `rootfs.1 (B)`. Linux read B's decremented attempt count of 2. |

The actual root device is derived from Linux's mount table and sysfs. The test also compares the device's partition name, the kernel command line, and RAUC's slot report. These checks run before and after the reboot.

### Build verification

The isolated HVF build took 16m20.709s, including Buildroot downloads and compilation. The 12 GiB builder disk reported 8.1 GiB used after the build, image assembly, and root filesystem comparison. During compilation, one sample showed 2,531 MiB available out of 3,918 MiB visible to Linux. The rebuild recreated `rootfs.tar` byte-for-byte from the existing pinned Buildroot tree. The SHA-256 of the kernel and U-Boot binaries also matched their original build output.

| Buildroot output | SHA-256 |
| --- | --- |
| `Image` | `ca53f60502db8fa3851851fcd985e6d800d5ff7e58e3e9a2af747293151d2c99` |
| `u-boot.bin` | `8ba80a4b6289f7652a691c8da2cbf24173cd0ed1ca0fdae447ffc2e80113c73b` |
| `rootfs.tar` | `ad28f252e16b157a6bfa5ddd2165e83dcea79ea1a817472c2e947bfbdb325a4b` |

Repeat the archive comparison in the build VM after running the full build.

```sh
set -eu
work="$HOME/firmware-build"
out="$work/output"
prior=$(mktemp -d "$work/recheck.XXXXXX")
cd "$out/images"
sha256sum Image u-boot.bin rootfs.tar > "$prior/sha256"
mv rootfs.tar "$prior/rootfs.tar"
make -C "$work/buildroot-2026.02.3" O="$out" BR2_DL_DIR="$work/downloads" rootfs-tar
sha256sum -c "$prior/sha256"
cmp rootfs.tar "$prior/rootfs.tar"
```

This compares archive regeneration in one build tree. The signed images contain locally generated cryptographic material and the recorded hashes above apply to the unsigned Buildroot outputs.

### Scope

The update test uses TCG because the U-Boot probe with writable flash stopped on an HVF assertion in QEMU 11.1.4. Linux emitted a flash suspend warning during shutdown in the TCG run. The tested reboot and power-off paths preserved the recorded boot state. Flash atomicity, automatic application health confirmation, and rollback remain outside this test.

## Device health and automatic rollback

On December 3, 2026, the health suite passed **9 of 9 trials** on the Apple M2 Pro with QEMU 11.1.4 TCG, one vCPU, and 512 MiB guest RAM. The 36 observed Linux boots had distinct boot IDs. The test verified the actual mounted root device, release, bootloader state, and application response on successful boots. It also checked the persistent data marker after updates and recovery. [Build and run the suite](build-and-test.md#run-the-validation-suite)

| Scenario | Passed | Result |
| --- | ---: | --- |
| Healthy signed update | 3/3 | RAUC confirmation restored B to three attempts. Release `2.0.0` stayed active and responsive through two more reboots in every trial. |
| Signed release with invalid calibration | 3/3 | The application exited during startup. Three unsuccessful B boots used the remaining attempts, and U-Boot returned to healthy release `1.0.0` on A with data intact. |
| Signed release with a stalled socket handler | 1/1 | The handler accepted the request and timed out on each of three boots. U-Boot returned to healthy A with data intact. |
| Missing-reboot control | 1/1 | The harness detected the absence of a guest reboot after its eight-second observation deadline. B remained on the same boot with two attempts left. |
| Unexpected-health control | 1/1 | The rollback assertion rejected a healthy response when a failed application was expected. B confirmed the boot and kept its attempt budget. |

The first fallback run exposed an unsupported U-Boot `continue` command. At zero, the dispatcher had proceeded to subtract one, underflowing the stored count. The corrected script guards both loading and decrementing with a positive-attempt check. The regression requires the explicit skip at zero and a subsequent healthy boot from A.

### Recovery timing

| Trial | Failed B boots | First B selection to healthy A | Initial upgrade reboot to healthy A |
| --- | ---: | ---: | ---: |
| Startup failure 1 | 3 | 14.606 s | 18.255 s |
| Startup failure 2 | 3 | 14.638 s | 18.281 s |
| Startup failure 3 | 3 | 14.566 s | 18.241 s |
| Unresponsive application | 3 | 20.929 s | 24.619 s |

The two timing windows end at the guest's successful health confirmation. The host measures them from the serial observations, with the upgrade window starting at the first reboot request. Startup health checks took 226–299 ms on successful boots, including RAUC confirmation. Application exits were detected in 30–34 ms. The three stalled-handler checks took 2,043–2,048 ms with a two-second application deadline. These measurements apply to the recorded virtual test configuration.

The stripped ARM64 health executable is 18,384 bytes. Across the 36 boot checks, Linux reported 1,180–1,196 KiB peak RSS and 8.609–20.149 ms of CPU time for the health process. These measurements use `getrusage(RUSAGE_SELF)` and exclude application and RAUC child-process usage.

Seven C unit cases passed in normal and AddressSanitizer plus UndefinedBehaviorSanitizer runs on both Apple Silicon macOS and Debian ARM64. The previous Alpine HVF and TCG smoke boots, malformed-reply and timeout controls, and signed A/B installation and untrusted-signer test passed again.

## Phase-aware interruption suite

On December 3, 2026, `firmware-test run --all` passed **35 supported trials** on an M2 Pro running QEMU 11.1.4. There were zero failed trials and zero skipped trials. Network interruption and insufficient storage were recorded as unsupported. The run took about 8 minutes 36 seconds across the recorded trial times.

| Scenario | Passed | Slot B samples matching payload after stop | Recovery time per trial | Final root |
| --- | ---: | --- | --- | --- |
| Before inactive-slot writes | 3/3 | 0, 0, 0 of 96 | 3.299, 3.166, 3.306 s | v1/A |
| Early inactive-slot writes | 3/3 | 8, 8, 8 of 96 | 3.240, 3.181, 3.187 s | v1/A |
| Late inactive-slot writes | 3/3 | 64, 69, 64 of 96 | 3.192, 3.184, 3.195 s | v1/A |
| Installed, before reboot | 3/3 | 96, 96, 96 of 96 | 3.188, 3.263, 3.168 s | v2/B |
| Corrupted bundle | 3/3 | 0, 0, 0 of 96 | 3.160, 3.177, 3.322 s | v1/A |
| Early-window control cut before writes | 3/3 detected | 0, 0, 0 of 96 | 3.297, 3.416, 3.353 s | v1/A |
| Late-window control cut after installation | 3/3 detected | 96, 96, 96 of 96 | 3.453, 3.241, 3.328 s | v2/B |

Recovery time starts before the second QEMU launch and ends after checking the booted device, application, counters, and data marker. The corruption trials use ordinary guest shutdown before restart. The interruption trials include QEMU exit status from SIGKILL in the report.

Every early and late cut captured RAUC's `Copying image to rootfs.1` progress. The counts describe sampled 4 KiB blocks at one-MiB spacing. The full partition hash differed from both the prepared baseline and the complete signed payload. The pre-write case stopped in the pre-install handler after signature verification, with the baseline hash intact. The post-install case recorded RAUC success, B activated, A still mounted, and a complete image hash before cutting QEMU. In the corruption case, RAUC verified the signature and the guest kernel reported `verity: … data block 0 is corrupted`. RAUC returned a failure and the inactive partition hash matched the baseline. An independent read of all 15 disks that recovered on A reproduced their post-stop slot B hashes. [Example from the clean-checkout demo](../examples/early-interruption.json)

The same run repeated the existing Alpine smoke and regression controls, the signed A/B and untrusted-signer workflow, healthy updates, application startup rollback, and heartbeat timeout rollback. Each update trial used a new disk copy and flash image. The preserved suite report records the raw partition hashes and paths to install and recovery console logs.

## GitHub Actions

The unit workflow runs on pushes and pull requests. The recorded run passed 26 Python tests, Ruff, seven native C checks, the same seven checks under AddressSanitizer and UndefinedBehaviorSanitizer, and GCC static analysis. [Unit workflow](../.github/workflows/quality.yml) · [Verified run](https://github.com/atharvj/firmware-update-tester/actions/runs/47264478877)

The manually dispatched integration workflow passed on a standard GitHub-hosted Ubuntu 26.04 x86-64 runner using QEMU 10.2.1 under TCG. Dependency setup took 22 seconds, the smoke test took 2.943 seconds, and the source build and signed fixture assembly took 25m17s. The build step increased used disk space from 58 to 64 GiB in the runner's rounded `df` output. The early interruption demo passed, and the full hosted run reported 16 passed, zero failed, zero skipped, and three unsupported. The three unsupported cases were HVF, network interruption, and insufficient storage. The repeated timings above and HVF remain local Apple Silicon tests. [Integration workflow](../.github/workflows/arm64-integration.yml) · [Verified run](https://github.com/atharvj/firmware-update-tester/actions/runs/47264477913)

## v0.2.0 release verification

On December 5, 2026, the M2 Pro reran the full suite with QEMU 11.1.4 using the two fixture sets built for v0.2.0. All 35 supported trials passed with zero failures and zero skips. Network interruption and insufficient storage were reported as unsupported. Summed trial time was 10m37s, and `--discard-disks` left 1.6 MiB of serial logs and JSON. The three startup-failure trials rolled back in 17.353–17.892 s from the first failed slot selection to confirmation. The heartbeat-timeout trial took 22.883 s over the same interval. The three early-write cuts took 4.498–4.712 s from QEMU restart through verification. These intervals measure different operations.

The verified offline import checked the archive hash and every fixture checksum. Read-only guest inspection found the public development certificate and system configuration in both factory trust directories. The C checks and sanitizer runs passed all seven cases, and the Python suite passed 35 tests. [Recorded rollback demo](../examples/rollback-demo.mp4) · [Unit CI](https://github.com/atharvj/firmware-update-tester/actions/runs/47507410210)

## SocketCAN boot verification

On December 7, 2026, the M2 Pro ran the v0.4.0 Buildroot fixture on QEMU 11.1.4 in TCG mode with one guest CPU and 512 MiB of guest RAM. The healthy CAN scenario confirmed slot B on three consecutive boots, accepting four frames with sequence wrap in 324–331 ms. In all eight CAN fault trials, the signed candidate stayed unconfirmed across three B boots. U-Boot skipped the exhausted slot, and A passed its application and CAN checks with the original DATA marker intact.

| Fault on slot B | Gate result | Detection across three boots | First B selection to healthy A |
| --- | --- | ---: | ---: |
| Missing peer messages | Startup timeout | 610 ms | 17.486 s |
| Invalid payload | Malformed frame | 7–8 ms | 15.767 s |
| Duplicate sequence | Duplicate | 112–114 ms | 15.873 s |
| Out-of-order sequence | Out of order | 112–118 ms | 15.875 s |
| Delayed frame | Received stale frame | 418–424 ms | 16.617 s |
| Explicit unhealthy status | Unhealthy | 9 ms | 16.248 s |
| Unrelated CAN ID | Startup timeout | 609–611 ms | 17.530 s |
| Short frame | Malformed frame | 8 ms | 15.848 s |

The complete Mac suite passed 46 trials with zero failures and zero skips in 13m04s of summed trial time. Network interruption and insufficient storage remained unsupported. OpenSysML v0.13.0 validated the model and its 20 procedures. The reports show 13 verified requirements and one uncovered watchdog requirement. A copy of the measured evidence with an incorrect CAN fault reason failed verification as expected. Unit checks passed 46 Python tests, Ruff, eight C checks in native and sanitizer builds, and hosted GCC static analysis. [Unit workflow run](https://github.com/atharvj/firmware-update-tester/actions/runs/47878878150)

Across 35 measured CAN gate executions, the receive gate used 2.562–5.096 ms of CPU per boot. The containing health process had a peak RSS of 1,312–1,328 KiB. The stripped AArch64 health and simulator binaries were 22,480 and 18,424 bytes. The CPU timings exclude the peer. Rollback timing includes guest reboots. It uses a different start point from QEMU interruption recovery.

```sh
./firmware-test prepare --release v0.4.0 --output .work/reference-can
./firmware-test run --all --reference .work/reference-can --discard-disks --output .work/can-validation
./scripts/fetch-sysml.sh
./firmware-test verify .work/can-validation/report.json --format html > requirements.html
```

[Raw guest results](https://github.com/atharvj/firmware-update-tester/releases/download/v0.4.0/report.json) · [Requirements report](https://github.com/atharvj/firmware-update-tester/releases/download/v0.4.0/requirements.html) · [Hosted integration](https://github.com/atharvj/firmware-update-tester/actions/runs/47878877190)
