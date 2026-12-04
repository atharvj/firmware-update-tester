#!/usr/bin/env python3
"""Verify a real RAUC A/B update and untrusted-signature rejection in QEMU."""

import argparse
from contextlib import contextmanager
from pathlib import Path
import os
import re
import secrets
import selectors
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
CPUS = {"hvf": "host", "tcg": "cortex-a57"}
SLOTS = {
    "A": ("vda2", "ROOT_A", "f1500000-0000-4000-8100-000000000002", "rootfs.0"),
    "B": ("vda3", "ROOT_B", "f1500000-0000-4000-8100-000000000003", "rootfs.1"),
}
MEDIA = "/mnt/fut-updates"


def require(condition, message):
    if not condition:
        raise ValueError(message)


class Console:
    def __init__(self, vm, serial):
        self.vm = vm
        self.serial = serial
        self.pending = b""
        self.events = selectors.DefaultSelector()
        self.events.register(vm.stdout, selectors.EVENT_READ)

    def send(self, command):
        self.vm.stdin.write(command.encode() + b"\n")

    def expect(self, pattern, timeout=60):
        deadline = time.monotonic() + timeout
        while True:
            match = re.search(pattern, self.pending, re.MULTILINE)
            if match:
                before = self.pending[:match.start()].replace(b"\r", b"").decode(errors="replace")
                self.pending = self.pending[match.end():]
                return before, match
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self.events.select(remaining):
                raise TimeoutError(f"Timed out waiting for {pattern!r}")
            chunk = os.read(self.vm.stdout.fileno(), 8192)
            if not chunk:
                raise EOFError(f"QEMU serial closed while waiting for {pattern!r}")
            self.serial.write(chunk)
            self.pending += chunk
            require(len(self.pending) <= 4 * 1024 * 1024, "Serial response exceeded 4 MiB")

    def run(self, command, timeout=60):
        nonce = secrets.token_hex(8)
        self.send(
            f"printf '\\n%s%s\\n' FUT_BEGIN_ {nonce}; {command}; fut_rc=$?; "
            f"printf '\\n%s%s=%s\\n' FUT_END_ {nonce} \"$fut_rc\""
        )
        self.expect(rb"^FUT_BEGIN_" + nonce.encode() + rb"\r*\n")
        output, match = self.expect(rb"^FUT_END_" + nonce.encode() + rb"=(\d+)\r*\n", timeout)
        return int(match[1]), output.strip()

    def check(self, command, timeout=60):
        status, output = self.run(command, timeout)
        require(status == 0, f"Guest command failed ({status}): {command}\n{output}")
        return output

    def power_off(self):
        self.send("poweroff")
        self.expect(rb"reboot: Power down")
        require(self.vm.wait(timeout=15) == 0, "QEMU failed during guest shutdown")


@contextmanager
def guest(qemu, accel, artifacts, run_dir, tag):
    command = [
        qemu, "-machine", "virt", "-accel", accel, "-cpu", CPUS[accel],
        "-m", "512M", "-smp", "1", "-display", "none", "-monitor", "none",
        "-serial", "stdio", "-nic", "none",
        "-bios", artifacts / "u-boot.bin",
        "-drive", f"if=pflash,index=1,format=raw,file={run_dir / 'environment.img'}",
        "-drive", f"if=virtio,format=raw,file={run_dir / 'device.img'}",
        "-drive", f"if=virtio,format=raw,readonly=on,file={artifacts / 'FUT_UPDATES.ext4'}",
    ]
    with (run_dir / f"{tag}.serial.log").open("wb", buffering=0) as serial, (
        run_dir / f"{tag}.qemu.log"
    ).open("wb") as errors, subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, bufsize=0,
    ) as vm:
        console = Console(vm, serial)
        try:
            yield console
        finally:
            console.events.close()
            if vm.poll() is None:
                vm.kill()


def wait_for_boot(console, slot, attempts, probe=""):
    console.expect(rb"^U-Boot 2026\.01 ")
    _, match = console.expect(
        rb"^FUT boot slot=([AB]) partuuid=([\da-f-]+) attempts=(\d+) probe=([^\r\n]*)\r*\n"
    )
    observed = tuple(part.decode() for part in match.groups())
    require(observed == (slot, SLOTS[slot][2], str(attempts), probe),
            f"Unexpected U-Boot selection: {observed!r}")
    console.expect(rb"login: ")
    console.send("root")
    console.expect(rb"(?m)^[^\r\n]*# ")
    print(f"U-Boot selected {slot}, remaining attempts {attempts}", flush=True)


def env(console):
    output = console.check("fw_printenv BOOT_ORDER BOOT_A_LEFT BOOT_B_LEFT")
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


def identity(console, slot, version):
    device, label, partuuid, rauc_slot = SLOTS[slot]
    identity_lines = console.check(
        "dev=$(awk '$5 == \"/\" {print $3; exit}' /proc/self/mountinfo) && "
        "node=$(readlink -f \"/sys/dev/block/$dev\") && "
        "printf 'ROOT=%s\\n' \"${node##*/}\" && "
        "grep '^PARTNAME=' \"$node/uevent\" && "
        "printf 'RELEASE=%s\\n' \"$(cat /etc/firmware-release)\" && "
        "printf 'BOOT_ID=%s\\n' \"$(cat /proc/sys/kernel/random/boot_id)\" && cat /proc/cmdline"
    )
    lines = identity_lines.splitlines()
    for expected in (f"ROOT={device}", f"PARTNAME={label}", f"RELEASE={version}"):
        require(expected in lines, f"Missing {expected} in guest identity:\n{identity_lines}")
    require(f"root=PARTUUID={partuuid}" in lines[-1].split() and
            f"rauc.slot={slot}" in lines[-1].split(), f"Unexpected kernel cmdline:\n{identity_lines}")
    boot_id = re.search(r"^BOOT_ID=([a-f\d-]{36})$", identity_lines, re.MULTILINE)
    require(boot_id is not None, f"Missing Linux boot ID:\n{identity_lines}")
    status = console.check("rauc status")
    require(re.search(rf"Booted from:\s+{re.escape(rauc_slot)}\s+\({slot}\)", status),
            f"RAUC did not report {rauc_slot} ({slot}):\n{status}")
    print(f"Linux {version} is mounted from /dev/{device} ({label}), boot ID {boot_id[1]}", flush=True)
    return boot_id[1]


def mount_media(console):
    console.check(f"mkdir -p {MEDIA} && mount -o ro -t ext4 /dev/vdb {MEDIA}")


def verify_update(qemu, accel, artifacts, run_dir):
    shutil.copyfile(artifacts / "factory.img", run_dir / "device.img")
    with (run_dir / "environment.img").open("xb") as flash:
        flash.truncate(64 * 1024 * 1024)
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
        rc, log = console.run(f"rauc install {MEDIA}/untrusted.raucb", timeout=120)
        require(rc != 0 and re.search(
            r"signature verification failed|certificate verify error|"
            r"self.signed certificate|unable to get local issuer certificate", log, re.IGNORECASE),
            f"Expected signer rejection (exit {rc}):\n{log}")
        require(env(console) == before, "Rejected bundle changed boot order or attempts")
        require(console.check("sha256sum /dev/vda3") == before_hash,
                "Rejected bundle changed the inactive partition")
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
        console.check(f"rauc install {MEDIA}/trusted.raucb", timeout=180)
        require(console.check("sha256sum /dev/vda3") != before_hash,
                "Trusted installation left the inactive partition unchanged")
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
