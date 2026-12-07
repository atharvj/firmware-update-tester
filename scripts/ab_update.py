#!/usr/bin/env python3
"""Verify a real RAUC A/B update and untrusted-signature rejection in QEMU."""

import argparse
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile

from qemu_guest import (
    CPUS, ROOT, env, guest, identity, mount_media, prepare_device, require, wait_for_boot,
)


def verify_update(qemu, accel, artifacts, run_dir):
    prepare_device(artifacts, run_dir)
    probe = secrets.token_hex(8)

    with guest(qemu, accel, artifacts, run_dir, "first-boot") as console:
        wait_for_boot(console, "A", 2)
        first_boot = identity(console, "A", "1.0.0")
        before = env(console)
        require(before == {"BOOT_ORDER": "A B", "BOOT_A_LEFT": "2", "BOOT_B_LEFT": "0"},
                f"Unexpected factory boot environment: {before}")
        console.check(
            "grep -q '^/dev/vda4 /data ext4 ' /proc/mounts && "
            f"fw_setenv fut_env_probe {probe} && "
            f"printf '%s\\n' {probe} > /data/update-test-probe && sync"
        )
        mount_media(console)
        before_hash = console.check("sha256sum /dev/vda3")
        rc, log = console.install("untrusted", timeout=120)
        rejection = re.search(
            r"signature verification failed|certificate verify error|"
            r"self.signed certificate|unable to get local issuer certificate", log, re.IGNORECASE)
        require(rc != 0 and rejection,
            f"Expected signer rejection (exit {rc}):\n{log}")
        after_rejection = env(console)
        rejected_hash = console.check("sha256sum /dev/vda3")
        require(after_rejection == before, "Rejected bundle changed boot order or attempts")
        require(rejected_hash == before_hash, "Rejected bundle changed the inactive partition")
        print(f"RAUC rejected the untrusted signer (exit {rc}); slot B SHA-256 and boot state match",
              flush=True)
        console.power_off()

    with guest(qemu, accel, artifacts, run_dir, "update") as console:
        wait_for_boot(console, "A", 1, probe)
        second_boot = identity(console, "A", "1.0.0")
        require(first_boot != second_boot, "Fresh start reused the Linux boot ID")
        probe_command = "grep -q '^/dev/vda4 /data ext4 ' /proc/mounts && cat /data/update-test-probe"
        require(console.check(probe_command) == probe, "Data marker did not survive guest shutdown")
        print("Disk data and the Linux-written U-Boot environment survived shutdown", flush=True)
        console.check("rauc status mark-good")
        require(env(console).get("BOOT_A_LEFT") == "3", "RAUC did not restore A's boot attempts")

        mount_media(console)
        status, log = console.install("trusted", timeout=180)
        require(status == 0 and "Verified inline signature by " in log,
                f"Trusted bundle installation failed (exit {status}):\n{log}")
        installed_hash = console.check("sha256sum /dev/vda3")
        require(installed_hash != before_hash, "Trusted installation left the inactive partition unchanged")
        installed = env(console)
        require(installed == {"BOOT_ORDER": "B A", "BOOT_A_LEFT": "3", "BOOT_B_LEFT": "3"},
                f"RAUC did not activate B: {installed}")
        print("RAUC installed the trusted bundle and activated B; requesting a Linux reboot", flush=True)
        console.send("reboot")

        wait_for_boot(console, "B", 2, probe)
        third_boot = identity(console, "B", "2.0.0")
        require(third_boot not in (first_boot, second_boot), "Linux did not report a new boot ID")
        booted = env(console)
        require(booted == {"BOOT_ORDER": "B A", "BOOT_A_LEFT": "3", "BOOT_B_LEFT": "2"},
                f"U-Boot did not decrement B's persistent attempt counter: {booted}")
        require(console.check(probe_command) == probe, "Data marker did not survive the slot switch")
        console.power_off()
    return {
        "final_version": "2.0.0", "active_partition": "/dev/vda3",
        "persistent_data_integrity": "verified",
        "actual": "Rejected the untrusted signer, then booted the trusted release from B",
        "evidence": {
            "boot_id": third_boot, "linux_environment": booted, "slot_b_before": before_hash.split()[0],
            "rejection": {"exit": rc, "diagnostic": rejection.group(), "boot_before": before,
                          "boot_after": after_rejection, "slot_b_sha256": rejected_hash.split()[0]},
            "activation": {"exit": status, "boot_environment": installed, "slot_b_sha256": installed_hash.split()[0]},
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--accel", choices=CPUS, default="tcg")
    parser.add_argument("--qemu", default="qemu-system-aarch64")
    parser.add_argument("--artifacts", type=Path, default=ROOT / ".work/ab-artifacts")
    args = parser.parse_args()
    if not shutil.which(args.qemu):
        parser.error(f"Cannot execute {args.qemu}. Install QEMU or pass --qemu.")
    artifacts = args.artifacts.resolve()
    missing = [name for name in ("factory.img", "u-boot.bin", "FUT_UPDATES.ext4")
               if not (artifacts / name).is_file()]
    if missing:
        parser.error(f"Missing artifacts in {artifacts}: {', '.join(missing)}")

    runs = ROOT / ".work/ab-runs"
    runs.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix=f"{args.accel}-", dir=runs))
    print(f"Run logs: {run_dir}", flush=True)
    try:
        verify_update(args.qemu, args.accel, artifacts, run_dir)
    except (EOFError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return 1
    print("PASS: rejected an untrusted RAUC bundle and rebooted from v1/A into v2/B")
    return 0


if __name__ == "__main__":
    sys.exit(main())
