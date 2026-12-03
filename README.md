# Firmware Update Tester

Firmware Update Tester is a local QEMU test harness for embedded Linux update and recovery workflows.

The current smoke test boots an Alpine ARM64 guest, verifies a serial challenge-response, and checks that Linux powers down cleanly. Signed A/B updates, installation fault injection, and rollback verification are planned.

## Quick start

On Apple Silicon macOS, use Python 3.10+, `curl`, `bsdtar`, and QEMU. macOS includes `curl` and `bsdtar`. Run the smoke test from the checkout.

```sh
brew install qemu
python3 scripts/boot-smoke.py --accel hvf
```

Use `--accel tcg` for software emulation or `--qemu /path/to/qemu-system-aarch64` to select a QEMU executable. The first run downloads and verifies an 89 MiB Alpine ISO. Later runs reuse the verified ISO cache.

The guest uses one vCPU and 256 MiB RAM, with no disk or network. Each run prints the log directory under `.work/runs/`. Read `serial.log` for guest boot and protocol output and `qemu.log` for emulator diagnostics.

[Architecture](docs/architecture.md) · [Validation and measured results](docs/validation.md) · [MIT license](LICENSE)
