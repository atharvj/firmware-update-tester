# Build and test the A/B guest

On macOS, the build uses an isolated Debian 13 ARM64 VM. The update test starts a separate QEMU guest with no network interface. The builder's SSH port binds to loopback, and the builder has no host directory mounts.

## Prerequisites

On Apple Silicon macOS, install QEMU with Homebrew and use Python 3.10 or later. The builder also uses the system SSH client and `hdiutil`. Plan for at least 10 GiB of free host storage. The builder uses 4 GiB RAM, four vCPUs, and a sparse 12 GiB virtual disk.

| Component | Pinned input |
| --- | --- |
| Debian 13 ARM64 builder | `20261130-2678` genericcloud image, SHA-512 checked by the launcher |
| Buildroot | `2026.02.3`, SHA-256 checked by the build script |
| Linux | `6.18.7` with the QEMU ARM64 board configuration and a local fragment |
| U-Boot | `2026.01` with `qemu_arm64_defconfig` and a local fragment |
| RAUC | `1.15.2` from the pinned Buildroot release |
| Compiler | Arm GNU Toolchain `14.2.rel1` for an AArch64 Linux build host |

The Debian package installation uses the release repositories. Buildroot checks the checksums of its source downloads. [Debian cloud images](https://cloud.debian.org/images/cloud/trixie/20261130-2678/) · [Buildroot downloads](https://buildroot.org/downloads/) · [U-Boot QEMU ARM](https://docs.u-boot.org/en/latest/board/emulation/qemu-arm.html) · [RAUC integration](https://rauc.readthedocs.io/en/latest/integration.html)

## Build the images

From the repository root, start the builder and wait for cloud-init. Retry the SSH command if the VM is still booting.

```sh
scripts/build-vm.sh start
scripts/build-vm.sh ssh 'sudo cloud-init status --wait'
scripts/build-vm.sh ssh '
  sudo apt-get update &&
  sudo apt-get install -y --no-install-recommends build-essential bc bison flex \
    rsync file cpio unzip wget curl git libssl-dev xz-utils zstd python3 \
    python3-setuptools patch diffutils gnupg ca-certificates e2fsprogs gdisk \
    u-boot-tools openssl
'
```

For a QEMU installation outside Homebrew's default prefix, pass `QEMU`, `QEMU_IMG`, and `QEMU_EFI` to the start command. `QEMU_EFI` points to `edk2-aarch64-code.fd`.

Copy the build inputs into the VM and run the build there.

```sh
scripts/build-vm.sh ssh 'mkdir -p "$HOME/fut"'
tar -cf - buildroot device scripts/build-image.sh scripts/assemble-update.sh scripts/slot_evidence.py |
  scripts/build-vm.sh ssh 'tar -xf - -C "$HOME/fut"'
scripts/build-vm.sh ssh 'cd "$HOME/fut" && scripts/build-image.sh && scripts/assemble-update.sh'
```

Buildroot generates the kernel, bootloader, and base root filesystem. Assembly adds the kernel and a release identifier to each version, provisions the factory disk, and creates signed RAUC verity bundles. The build VM generates and retains the private development keys. The exported update disk holds only the bundles.

## Run the update test

Retrieve the artifacts and shut down the build VM when finished with it.

```sh
mkdir -p .work/ab-artifacts
scripts/build-vm.sh ssh 'tar -cSf - -C "$HOME/firmware-build/artifacts" .' |
  bsdtar -xf - -C .work/ab-artifacts
(cd .work/ab-artifacts && shasum -a 256 -c SHA256SUMS)
scripts/build-vm.sh stop
python3 scripts/test-ab-update.py
```

The test clones the factory disk, gives the guest a separate flash image, and attaches the update media read-only. It verifies untrusted signer rejection and the contents of the inactive partition, then restarts the VM with the same disk and flash. It installs the trusted release from A and issues a Linux reboot to B. The host checks the U-Boot serial messages, Linux's mounted root device and boot ID, the release file, and RAUC's reported slot. Each run saves its logs and device state under `.work/ab-runs/`.

The update guest defaults to TCG. QEMU 11.1.4 on the tested M2 Pro aborted on an HVF assertion with U-Boot and writable pflash. The Debian build VM uses HVF. For a custom QEMU executable, pass `--qemu /path/to/qemu-system-aarch64` to the update test.

## Run the health and rollback tests

With the same builder and source checkout, use `--health` to cross-compile the C health service and demo application into a separate set of images. The health fixtures use the same Buildroot build and signing workflow as the A/B test above.

If the builder is stopped, start it with `scripts/build-vm.sh start` and wait for SSH before assembling the fixtures.

```sh
scripts/build-vm.sh ssh 'cd "$HOME/fut" && scripts/assemble-update.sh --health'
mkdir -p .work/health-artifacts
scripts/build-vm.sh ssh 'tar -cSf - -C "$HOME/firmware-build/health-artifacts" .' |
  bsdtar -xf - -C .work/health-artifacts
(cd .work/health-artifacts && shasum -a 256 -c SHA256SUMS)
scripts/build-vm.sh stop
python3 scripts/test-rollback.py
```

The default suite runs three healthy updates, three rollbacks from an application startup failure, one rollback from a heartbeat timeout, and two harness controls. Each trial starts with a fresh factory disk copy and flash image. For an individual scenario use `python3 scripts/test-rollback.py --help`. The runner keeps serial logs, disk and flash state, and a `report.json` with boot IDs, attempt counts, and health measurements in each directory under `.work/rollback-runs/`.

The shared C health checks also run as native unit tests on macOS and Linux. Make the targets below from the checkout. The sanitizer target uses AddressSanitizer and UndefinedBehaviorSanitizer.

```sh
make -C device test
make -C device sanitize
```

## Build and run the failure suite

On macOS, use the builder setup above. Transfer the current source with the same `tar` command, then assemble the failure fixture. The previous A/B fixture is also required for `run --all`.

```sh
scripts/build-vm.sh ssh 'cd "$HOME/fut" && scripts/assemble-update.sh --failure'
mkdir -p .work/failure-artifacts
scripts/build-vm.sh ssh 'tar -cSf - -C "$HOME/firmware-build/failure-artifacts" .' |
  bsdtar -xf - -C .work/failure-artifacts
(cd .work/failure-artifacts && shasum -a 256 -c SHA256SUMS)
scripts/build-vm.sh stop
scripts/demo.sh
```

On Ubuntu 26.04 x86-64, you can build directly from a clean checkout. Buildroot selects the pinned ARM64 cross-toolchain for the Linux host architecture. Install the build and emulation dependencies inside the Linux development environment. Ubuntu 24.04 can build the images and run the Alpine smoke test. Its packaged QEMU 8.2.2 fails the writable-flash boot on U-Boot's first `saveenv`. If using that host, provide a newer QEMU with `--qemu` when running the update tests. [QEMU flash compatibility issue](https://gitlab.com/qemu-project/qemu/-/issues/2343) · [Upstream fix](https://github.com/qemu/qemu/commit/2563be6317fa9b5e661d79581538c704ecb90a1a)

```sh
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  bc bison build-essential ca-certificates cpio curl e2fsprogs file flex gdisk git \
  libarchive-tools libssl-dev openssl patch python3 python3-setuptools qemu-system-arm \
  rsync unzip wget xz-utils zstd
export FUT_BUILD_DIR="$PWD/.work/linux-build"
scripts/build-image.sh
scripts/assemble-update.sh
scripts/assemble-update.sh --failure
scripts/demo.sh --artifacts "$FUT_BUILD_DIR/failure-artifacts"
./firmware-test run --all --artifacts "$FUT_BUILD_DIR/failure-artifacts" \
  --legacy-artifacts "$FUT_BUILD_DIR/artifacts"
```

The failure fixture uses the 226 MiB factory disk, the 96 MiB read-only update medium, U-Boot firmware, and `slot-evidence.json`. The assembly command derives the expected payload and sample hashes from the exact root image put into the signed bundle. To test another compatible build, generate this artifact set and point `--artifacts` at it. The fixture expects the reference GPT layout, guest observer, health service, and release identifiers. `--legacy-artifacts` selects the M2 signature-and-reboot fixture separately.

The default complete suite repeats the interruption, corruption, phase controls, healthy update, and startup-failure rollback three times. Use `--trials 1` for a shorter run. Exit codes are 0 for passed supported scenarios, 1 for a failed scenario, and 2 for invalid arguments or missing prerequisites. Unsupported scenarios are shown separately. Each requested supported test needs its prerequisites for the suite to return success.

```sh
./firmware-test run interrupt-late-write --trials 3 --output .work/late-write
./firmware-test report .work/late-write/report.json
./firmware-test report .work/late-write/report.json --format json
```

### Setup measurements

A clean GitHub clone on Apple Silicon macOS ran the cold quick start in 14.57 seconds using an explicitly supplied QEMU 11.1.4 executable. That time includes the verified Alpine download and guest boot. The checkout had no existing image cache. It used 89 MiB for the ISO and logs. Running the early interruption demo with the documented prebuilt artifact input took 10.30 seconds and added 53 MiB of allocated storage on APFS. [Actual demo report](../examples/early-interruption.json)

A separate source-only export ran the same cold smoke test in 28.12 seconds and the early interruption demo in 9.95 seconds. Together they used 142 MiB for the ISO, logs, and retained trial disk.

The full source build needs more space and time. The recorded M2 Pro build of the pinned base guest took 16m20.709s. The Debian build disk used 8.3 GiB after assembling the failure fixture. Keep roughly 10 GiB free before building locally. The full repeated suite used another 3.1 GiB for its logs and retained trial disks on APFS. Results depend on the package cache, filesystem, and network.

### Inspect an interrupted update

Run the demo into a new directory. Compare RAUC's signature, pre-write, and copy messages with the recovery log and the disk evidence in the report.

```sh
scripts/demo.sh --output .work/my-interruption
grep -E 'Verified inline signature|FUT_INSTALL|Copying image' \
  .work/my-interruption/interrupt-early-write-1/install.serial.log
grep -E 'FUT boot slot=|FUT_HEALTH result=ok|ROOT=vda2' \
  .work/my-interruption/interrupt-early-write-1/recovery.serial.log
./firmware-test report .work/my-interruption/report.json --format json
```

Find the three slot B hashes in the JSON. The post-stop hash should differ from both the prepared baseline and the complete payload. Check that the recovered Linux root is `/dev/vda2`, the release is `1.0.0`, and the persistent data comparison passed. Explain why RAUC had started copying B without having activated it.
