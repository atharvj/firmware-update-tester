"""Serial transport and observations shared by the QEMU update tests."""

from contextlib import contextmanager
from pathlib import Path
import os
import re
import secrets
import selectors
import shutil
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
CPUS = {"hvf": "host", "tcg": "cortex-a57"}
SLOTS = {
    "A": ("vda2", "ROOT_A", "f1500000-0000-4000-8100-000000000002", "rootfs.0"),
    "B": ("vda3", "ROOT_B", "f1500000-0000-4000-8100-000000000003", "rootfs.1"),
}
MEDIA = "/mnt/fut-updates"
RAUC_PROGRESS = re.compile(rb"^\s*(\d{1,3})% ([\w .-]+)$")


def require(condition, message):
    if not condition:
        raise ValueError(message)


class Console:
    def __init__(self, vm, serial, deadline=None):
        self.vm = vm
        self.serial = serial
        self.deadline = deadline
        self.pending = b""
        self.install_progress = None
        self.events = selectors.DefaultSelector()
        self.events.register(vm.stdout, selectors.EVENT_READ)

    def send(self, command):
        self.vm.stdin.write(command.encode() + b"\n")

    def pump(self, timeout):
        if not self.events.select(timeout):
            return False
        chunk = os.read(self.vm.stdout.fileno(), 8192)
        if not chunk:
            raise EOFError("QEMU serial closed")
        self.serial.write(chunk)
        if self.install_progress is not None:
            self.show_install_progress(chunk)
        self.pending += chunk
        require(len(self.pending) <= 4 * 1024 * 1024, "Serial response exceeded 4 MiB")
        return True

    def expect(self, pattern, timeout=60):
        deadline = time.monotonic() + timeout
        if self.deadline is not None:
            deadline = min(deadline, self.deadline)
        while True:
            match = re.search(pattern, self.pending, re.MULTILINE)
            if match:
                before = self.pending[:match.start()].replace(b"\r", b"").decode(errors="replace")
                self.pending = self.pending[match.end():]
                return before, match
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self.pump(remaining):
                raise TimeoutError(f"Timed out waiting for {pattern!r}")

    def begin(self, command):
        nonce = secrets.token_hex(8)
        self.send(
            f"printf '\\n%s%s\\n' FUT_BEGIN_ {nonce}; {command}; fut_rc=$?; "
            f"printf '\\n%s%s=%s\\n' FUT_END_ {nonce} \"$fut_rc\""
        )
        self.expect(rb"^FUT_BEGIN_" + nonce.encode() + rb"\r*\n")
        return rb"^FUT_END_" + nonce.encode() + rb"=(\d+)\r*\n"

    def finish(self, end_pattern, timeout=60):
        command = "RAUC installation" if self.install_progress is not None else "Guest command"
        try:
            output, match = self.expect(end_pattern, timeout)
        except TimeoutError as error:
            raise TimeoutError(f"{command} did not finish before the deadline. See the guest serial log.") from error
        finally:
            self.install_progress = None
        return int(match[1]), output.strip()

    def begin_install(self, bundle):
        print(f"RAUC installing {bundle}.raucb", flush=True)
        self.install_progress = (b"", None, -10)
        return self.begin(f"rauc install {MEDIA}/{bundle}.raucb")

    def install(self, bundle, timeout=90):
        return self.finish(self.begin_install(bundle), timeout)

    def show_install_progress(self, chunk):
        remainder, last_stage, last_percent = self.install_progress
        *lines, remainder = (remainder + chunk).split(b"\n")
        for line in lines:
            match = RAUC_PROGRESS.fullmatch(line.rstrip(b"\r"))
            if match:
                percent = int(match[1])
                stage = match[2]
                if stage != last_stage or percent >= last_percent + 10:
                    print(f"  RAUC {percent:3d}% {stage.decode()}", flush=True)
                    last_stage, last_percent = stage, percent
        self.install_progress = (remainder, last_stage, last_percent)

    def run(self, command, timeout=60):
        return self.finish(self.begin(command), timeout)

    def check(self, command, timeout=60):
        status, output = self.run(command, timeout)
        require(status == 0, f"Guest command failed ({status}): {command}\n{output}")
        return output

    def power_off(self):
        self.send("poweroff")
        self.expect(rb"reboot: Power down")
        require(self.vm.wait(timeout=15) == 0, "QEMU failed during guest shutdown")

    def terminate_abruptly(self):
        require(self.vm.poll() is None, "QEMU stopped before the requested interruption")
        self.vm.kill()
        require(self.vm.wait(timeout=10) == -signal.SIGKILL, "QEMU did not exit from SIGKILL")
        remaining = self.vm.stdout.read()
        self.serial.write(remaining)
        self.pending += remaining


@contextmanager
def guest(qemu, accel, artifacts, run_dir, tag, timeout=None, write_limit=None):
    def drive_path(path):
        # QEMU uses double commas inside a -drive option value.
        return str(path).replace(",", ",,")

    # Keep the serial console moving if the host cannot finish a block write.
    disk = f"if=virtio,format=raw,werror=report,file={drive_path(run_dir / 'device.img')}"
    if write_limit is not None:
        disk += f",cache=writethrough,bps_wr={write_limit}"
    command = [
        qemu, "-machine", "virt", "-accel", accel, "-cpu", CPUS[accel],
        "-m", "512M", "-smp", "1", "-display", "none", "-monitor", "none",
        "-serial", "stdio", "-nic", "none",
        "-bios", artifacts / "u-boot.bin",
        "-drive", f"if=pflash,index=1,format=raw,file={drive_path(run_dir / 'environment.img')}",
        "-drive", disk,
        "-drive", f"if=virtio,format=raw,readonly=on,file={drive_path(artifacts / 'FUT_UPDATES.ext4')}",
    ]
    with (run_dir / f"{tag}.serial.log").open("wb", buffering=0) as serial, (
        run_dir / f"{tag}.qemu.log"
    ).open("wb") as errors, subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, bufsize=0,
    ) as vm:
        deadline = None if timeout is None else time.monotonic() + timeout
        console = Console(vm, serial, deadline)
        try:
            yield console
        finally:
            console.events.close()
            if vm.poll() is None:
                vm.kill()


def prepare_device(artifacts, run_dir):
    source = artifacts / "factory.img"
    destination = run_dir / "device.img"
    options = ["-c"] if sys.platform == "darwin" else ["--reflink=auto", "--sparse=always"]
    result = subprocess.run(["cp", *options, source, destination], capture_output=True, timeout=60)
    if result.returncode:
        shutil.copyfile(source, destination)
    with (run_dir / "environment.img").open("xb") as flash:
        flash.truncate(64 * 1024 * 1024)


def observe_boot(console, slot, attempts, probe=""):
    console.expect(rb"^U-Boot 2026\.01 ")
    selection_log, match = console.expect(
        rb"^FUT boot slot=([AB]) partuuid=([\da-f-]+) attempts=([^ \r\n]+) probe=([^\r\n]*)\r*\n"
    )
    observed = tuple(part.decode() for part in match.groups())
    require(observed == (slot, SLOTS[slot][2], str(attempts), probe),
            f"Unexpected U-Boot selection: {observed!r}")
    print(f"U-Boot selected {slot}, remaining attempts {attempts}", flush=True)
    return selection_log


def login(console):
    console.expect(rb"login: ")
    console.send("root")
    console.expect(rb"(?m)^[^\r\n]*# ")


def wait_for_boot(console, slot, attempts, probe=""):
    observe_boot(console, slot, attempts, probe)
    login(console)


def env(console):
    output = console.check("fw_printenv BOOT_ORDER BOOT_A_LEFT BOOT_B_LEFT")
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


def identity(console, slot, version, show=True):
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
    if show:
        print(f"Linux {version} is mounted from /dev/{device} ({label}), boot ID {boot_id[1]}", flush=True)
    return boot_id[1]


def mount_media(console):
    console.check(f"mkdir -p {MEDIA} && mount -o ro -t ext4 /dev/vdb {MEDIA}")
