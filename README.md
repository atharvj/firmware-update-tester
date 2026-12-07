# Firmware Update Tester

Test how an embedded Linux device recovers from a failed RAUC A/B update. The tester runs a real ARM64 guest in QEMU and checks what boots, whether the application responds, and whether user data survives.

```text
$ ./firmware-test demo rollback
RAUC installing startup-failure.raucb
...
U-Boot selected B, remaining attempts 0
Linux 2.1.0 on slot B (/dev/vda3): application failed (application-exited) in 53 ms
U-Boot selected A, remaining attempts 2
Automatic rollback: U-Boot skipped exhausted slot B
PASSED      rollback #1 [Linux 1.0.0, slot A, /dev/vda2]
```

[Watch the rollback demo](examples/rollback-demo.mp4) · [Watch an interrupted install](examples/terminal-demo.mp4)

## Quick start

Use Python 3.10+, `curl`, and a recent `qemu-system-aarch64`. On Apple Silicon macOS, install QEMU with `brew install qemu`. On Ubuntu 26.04, install `qemu-system-arm` and `libarchive-tools`.

```sh
git clone https://github.com/atharvj/firmware-update-tester.git
cd firmware-update-tester
./firmware-test prepare
./firmware-test demo rollback
```

`prepare` downloads and verifies the reference disks and bundles from the [v0.4.0 release](https://github.com/atharvj/firmware-update-tester/releases/tag/v0.4.0). Use `prepare --build` to build them from source.

- `./firmware-test list` shows all scenarios. Try `demo interruption`, `demo signature`, or `demo corruption` to see the other failure paths.
- `./firmware-test demo can` installs a signed update, fails its virtual CAN health check, and verifies automatic recovery. [CAN protocol and setup](docs/socketcan.md)
- `./firmware-test run --all --discard-disks` runs the full suite and keeps the JSON and serial logs.
- `./firmware-test report` summarizes the latest run in the default output directory. Pass a custom `report.json` path for other runs. Add `--format html > report.html` for an offline report.

QEMU termination tests virtual recovery. Physical power loss and flash durability require hardware tests.

[Setup and troubleshooting](docs/build-and-test.md) · [Architecture](docs/architecture.md) · [SysML and requirements](docs/mbse.md) · [Validation](docs/validation.md) · [License](LICENSE)
