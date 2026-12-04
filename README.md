# Firmware Update Tester

Firmware Update Tester is a local QEMU test harness for embedded Linux update and recovery workflows.

The reference tests boot Buildroot Linux with U-Boot and install signed RAUC bundles. They verify that an untrusted signer is rejected, that a healthy update stays active across reboots, and that a correctly signed update with a failing application rolls back after its boot attempts are exhausted.

## Quick start — boot smoke test

On Apple Silicon macOS, use Python 3.10+, `curl`, `bsdtar`, and QEMU. macOS includes `curl` and `bsdtar`. Run the smoke test from the checkout.

```sh
brew install qemu
python3 scripts/boot-smoke.py --accel hvf
```

Use `--accel tcg` for software emulation or `--qemu /path/to/qemu-system-aarch64` to select a QEMU executable. The first run downloads and verifies an 89 MiB Alpine ISO. Later runs reuse the verified ISO cache.

The guest uses one vCPU and 256 MiB RAM, with no disk or network. Each run prints the log directory under `.work/runs/`. Read `serial.log` for guest boot and protocol output and `qemu.log` for emulator diagnostics.

## Signed A/B updates and automatic rollback

Build the disk images and local development bundles in an isolated Debian ARM64 VM. The offline tests run a separate QEMU guest and save serial logs and per-boot measurements. [Build and test the A/B guest](docs/build-and-test.md)

[Architecture](docs/architecture.md) · [Validation and measured results](docs/validation.md) · [MIT license](LICENSE)
