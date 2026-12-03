# Firmware Update Tester

Firmware Update Tester is a local test platform in development for embedded Linux updates. The goal is to exercise signed A/B updates in QEMU, interrupt installation at a known phase, and check which version and partition the guest actually boots.

**Milestone 1** boots an Alpine ARM64 Linux kernel and verifies a two-way serial exchange on an Apple M2 Pro. The guest runs with one vCPU, 256 MiB RAM, and its network and disks disconnected. Signed updates, boot selection, rollback, and CI are future milestones.

## Run the boot smoke test

Use macOS on Apple Silicon with Python 3.10+, `curl`, `bsdtar`, and `qemu-system-aarch64`. macOS provides `curl` and `bsdtar`. Homebrew provides QEMU.

```sh
brew install qemu
python3 scripts/boot-smoke.py --accel hvf
python3 scripts/boot-smoke.py --accel tcg
```

For the project-local QEMU already prepared on the original test Mac, the equivalent command is:

```sh
python3 scripts/boot-smoke.py --accel hvf --qemu .work/qemu/qemu-system-aarch64
```

The first run downloads and verifies an 89 MiB Alpine ISO. Later runs verify and reuse the copy in `.work/images/`. Each run prints its unique log directory under `.work/runs/`. Success prints the kernel release, architecture, boot ID, and elapsed VM time. Open `serial.log` for Linux boot and protocol messages or `qemu.log` for emulator diagnostics. Run `--accel tcg` where HVF is unavailable. The TCG command also targets Linux hosts with QEMU ARM system emulation and `bsdtar` installed, with Linux host validation pending.

## Project notes

- [Architecture, alternatives, and RAUC integration plan](docs/architecture.md)

Project code is [MIT-licensed](LICENSE). QEMU and the Alpine guest are fetched separately under their upstream licenses. See the [dependency notes](docs/architecture.md#license-scope).
