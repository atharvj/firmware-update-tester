# Prepare and test the reference guest

## Downloads and local builds

`./firmware-test prepare` downloads the versioned reference archive, verifies its SHA-256 and each fixture's internal checksum, and installs both fixture sets under `.work/reference`. Repeating the command verifies and reuses that directory. Use `--release TAG` to choose a release or `--output DIR` for a separate reference. Older fixtures still run their original scenarios. [Use a separate reference directory to try SocketCAN](socketcan.md).

For an offline import, use the archive and SHA-256 from the [release](https://github.com/atharvj/firmware-update-tester/releases/tag/v0.4.0).

```sh
./firmware-test prepare --archive reference-arm64.tar.gz --sha256 "$(cut -d ' ' -f 1 reference-arm64.sha256)"
```

To build from source, run the command below. Choose a new output directory if you already downloaded the reference.

```sh
./firmware-test prepare --build --output .work/local-reference
./firmware-test demo rollback --reference .work/local-reference
```

On Apple Silicon, the build starts an isolated Debian 13 ARM64 VM, installs dependencies there, and transfers only the build inputs and finished images. It uses HVF, four vCPUs, 4 GiB RAM, a sparse 12 GiB virtual disk, and SSH bound to loopback. Allow at least 10 GiB of free host storage before the first build. An existing VM and build cache are reused. For a custom QEMU installation, set `FUT_QEMU`, `QEMU_IMG`, and `QEMU_EFI` to the executable paths and the location of `edk2-aarch64-code.fd`.

On ARM64 or x86-64 Linux, the command builds as the current user with the pinned ARM64 cross-toolchain. An Ubuntu build environment needs these dependencies.

```sh
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  bc bison build-essential ca-certificates cpio curl e2fsprogs file flex gdisk git \
  libarchive-tools libssl-dev openssl patch python3 python3-setuptools qemu-system-arm \
  rsync unzip wget xz-utils zstd
```

The build pins Debian's ARM64 cloud image, Buildroot 2026.02.3, Linux 6.18.7, U-Boot 2026.01, RAUC 1.15.2, and the Arm GNU Toolchain 14.2.rel1. The [release assets](https://github.com/atharvj/firmware-update-tester/releases/tag/v0.4.0) include the source and license material for the distributed guest. The factory disks include the public development trust certificate. The private signing material stays in the builder. [Buildroot license collection](https://buildroot.org/downloads/manual/manual.html#legal-info)

If you reuse a Buildroot cache from before v0.4.0, reconfigure its Linux kernel once so it includes built-in CAN, CAN_RAW, and vcan:

```sh
# Run in the Linux build directory, or over scripts/build-vm.sh ssh from macOS.
make -C buildroot-2026.02.3 O="$PWD/output" BR2_DL_DIR="$PWD/downloads" linux-reconfigure -j4
```

Then rerun `prepare --build`. A fresh build already enables these options.

Each fresh builder generates its own certificates. Rebuilt disks can differ due to signatures and filesystem metadata. The v0.4.0 fixture certificate is valid until December 4, 2027 UTC. If rebuilding after expiration, use a fresh builder or a new Linux `FUT_BUILD_DIR` to generate new development keys.

## Run the validation suite

```sh
./firmware-test list
./firmware-test run --all --discard-disks --output .work/my-validation
./firmware-test report .work/my-validation/report.json
./firmware-test report .work/my-validation/report.json --format html > validation.html
```

The default suite repeats the timed cuts, corruption, wrong-phase controls, healthy update, and startup-failure rollback three times. Add `--trials 1` for a single pass. A failed check exits 1. A missing prerequisite or invalid argument exits 2. Unsupported scenarios are listed separately. Successful runs normally retain disposable disks and flash files. With `--discard-disks`, passing trials keep their evidence and logs while failed trials also retain their disks.

| Demo | What it verifies |
| --- | --- |
| `demo rollback` | A valid update installs. The new app fails, three attempts expire, and U-Boot returns to slot A. |
| `demo interruption` | QEMU stops while RAUC writes slot B. The tester verifies partial writes, restarts the same disk, and checks slot A. |
| `demo signature` | RAUC rejects an untrusted signer. The same trial then verifies a trusted update and slot B boot. |
| `demo corruption` | The signer is trusted. Linux dm-verity detects modified bundle data and RAUC rejects it. |

RAUC progress describes installer stages. The interruption test determines what reached the disk using sampled writes and full partition hashes. The JSON preserves those measurements and the raw log directory. `--format json` preserves the existing report schema.

Use `--reference DIR` for a custom prepared fixture root. `--artifacts DIR` and `--legacy-artifacts DIR` still accept the individual fixture directories. Custom images need the reference GPT layout, guest observer, health service, and release identifiers. See [the architecture](architecture.md) for the storage and boot layout.

## Troubleshooting

- Run `./firmware-test run boot` to check QEMU and serial I/O independently. It downloads a pinned 89 MiB Alpine ISO and also needs `bsdtar`.
- Provide `--qemu PATH` or set `FUT_QEMU` when QEMU is outside `PATH`. The update guest uses TCG. The packaged QEMU 8.2.2 on Ubuntu 24.04 fails when U-Boot saves its environment to writable flash. QEMU 10.2.1 on Ubuntu 26.04 and QEMU 11.1.4 on Apple Silicon have passed. [Upstream flash issue](https://gitlab.com/qemu-project/qemu/-/issues/2343)
- Open the trial's `*.serial.log` for guest boot and RAUC details, or `*.qemu.log` for emulator errors. If a prepared fixture fails checksum verification, download or build into a new directory with `--output` and use `--reference`.
- With retained disks, the earlier three-trial Mac suite used 3.1 GiB. The initial pinned Buildroot build took 16m21s on the measured M2 Pro. Actual setup time depends on the mirrors, cache, and host resources. [Test results](validation.md)
