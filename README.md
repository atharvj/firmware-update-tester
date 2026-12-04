# Firmware Update Tester

Firmware Update Tester is a local QEMU test harness for embedded Linux update and recovery workflows.

The reference test boots Buildroot Linux with U-Boot, rejects an update signed by an untrusted key, and installs a signed RAUC bundle. It then reboots from v1 in slot A to v2 in slot B and checks the mounted root partition, software version, and bootloader state.

## Quick start — boot smoke test

On Apple Silicon macOS, use Python 3.10+, `curl`, `bsdtar`, and QEMU. macOS includes `curl` and `bsdtar`. Run the smoke test from the checkout.

```sh
brew install qemu
python3 scripts/boot-smoke.py --accel hvf
```

Use `--accel tcg` for software emulation or `--qemu /path/to/qemu-system-aarch64` to select a QEMU executable. The first run downloads and verifies an 89 MiB Alpine ISO. Later runs reuse the verified ISO cache.

The guest uses one vCPU and 256 MiB RAM, with no disk or network. Each run prints the log directory under `.work/runs/`. Read `serial.log` for guest boot and protocol output and `qemu.log` for emulator diagnostics.

## Signed A/B update test

Build the disk images and local development bundles in an isolated Debian ARM64 VM, then run the offline update test in a separate QEMU guest. [Build and test the A/B guest](docs/build-and-test.md)

[Architecture](docs/architecture.md) · [Validation and measured results](docs/validation.md) · [MIT license](LICENSE)
