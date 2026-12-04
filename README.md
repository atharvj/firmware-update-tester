# Firmware Update Tester

Firmware Update Tester exercises RAUC A/B updates on real ARM64 Linux guests in QEMU. Embedded Linux developers and validation teams can use it to check which release boots after a rejected bundle, an application failure, or an interrupted installation.

The reference suite covers trusted and untrusted signatures, corrupted bundle data, startup failure, a stalled health check, and abrupt QEMU termination before writes, during early and late writes, and after installation. The interruption tests check the raw inactive partition and verify the booted release, application health, boot counters, and persistent data after restart.

## Quick start

Use Python 3.10+, `curl`, `bsdtar`, and `qemu-system-aarch64`. On Apple Silicon macOS, Homebrew supplies QEMU. On Ubuntu, install `qemu-system-arm` and `libarchive-tools`.

```sh
./firmware-test list
./firmware-test run boot
```

The smoke test downloads and verifies an 89 MiB Alpine ISO, boots Linux, and checks a serial challenge-response. It saves a JSON report and logs under `.work/validation-runs/`. Use `--qemu /path/to/qemu-system-aarch64` to select an executable.

## Run an interrupted update

Build the reference artifacts using the [Buildroot and QEMU instructions](docs/build-and-test.md). Then run the reproducible early-write demonstration.

```sh
scripts/demo.sh
```

Use `./firmware-test run --all` for the supported guest suite and `./firmware-test report <report.json>` to read a saved result. The reference system uses offline bundle media, a fixed virtual disk layout, and local development keys. Physical flash and power-loss behavior require separate hardware tests. [Example JSON report](examples/early-interruption.json) · [Architecture](docs/architecture.md) · [Validation results](docs/validation.md) · [MIT license](LICENSE)

The recorded demo follows a real early-write cut through RAUC's copy log, the partial disk write, and a fresh boot into healthy slot A with the original data. [23-second terminal recording](examples/terminal-demo.mp4) · [Terminal transcript](examples/terminal-demo.txt) · [Matching report](examples/terminal-demo-report.json)

GitHub Actions runs unit tests and static checks on pushes and pull requests. A separate, manually dispatched workflow builds the ARM64 guest and runs the Linux-supported QEMU suite. [CI coverage and results](docs/validation.md#github-actions)
