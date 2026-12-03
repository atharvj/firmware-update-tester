#!/usr/bin/env python3
"""Boot a real ARM64 Linux guest and verify a serial round trip."""

import argparse
import gzip
import hashlib
import os
from pathlib import Path
import re
import secrets
import selectors
import shutil
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
ISO_NAME = "alpine-virt-3.24.4-aarch64.iso"
ISO_URL = f"https://dl-cdn.alpinelinux.org/alpine/v3.24/releases/aarch64/{ISO_NAME}"
ISO_SHA256 = "cf88d8ba67389d20d9ed307366b52e487c15d7d3ee3233b62b95f709daa1d430"
BOOT_ID = re.compile(rb"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
CPUS = {"hvf": "host", "tcg": "cortex-a57"}


def verify_iso(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != ISO_SHA256:
        raise ValueError(f"SHA-256 mismatch for {path}. Remove it and retry.")


def fetch_iso(cache):
    cache.mkdir(parents=True, exist_ok=True)
    iso = cache / ISO_NAME
    if not iso.exists():
        with tempfile.TemporaryDirectory(dir=cache) as download:
            candidate = Path(download) / ISO_NAME
            subprocess.run(
                ["curl", "--fail", "--show-error", "--silent", "--location",
                 "--max-time", "180", "--output", candidate, ISO_URL],
                check=True,
            )
            verify_iso(candidate)
            candidate.replace(iso)
    else:
        verify_iso(iso)
    return iso


def prepare_boot_files(iso, directory):
    # Alpine's aarch64 vmlinuz is an EFI zboot wrapper around a gzip payload.
    wrapped = subprocess.check_output(
        ["bsdtar", "-xOf", iso, "boot/vmlinuz-virt"], timeout=30
    )
    if wrapped[:8] != b"MZ\0\0zimg" or wrapped[24:32] != b"gzip\0\0\0\0":
        raise ValueError("Unexpected Alpine EFI zboot kernel header")
    offset, length = struct.unpack_from("<II", wrapped, 8)
    if offset < 64 or not 0 < length <= len(wrapped) - offset:
        raise ValueError("Alpine EFI zboot payload is outside the kernel file")
    image = gzip.decompress(wrapped[offset:offset + length])
    if image[56:60] != b"ARMd":
        raise ValueError("Kernel payload lacks the AArch64 Image magic")
    kernel = directory / "Image"
    kernel.write_bytes(image)

    # Linux accepts concatenated initramfs archives. Add one small PID 1 script.
    initrd = directory / "initramfs"
    with initrd.open("wb") as output:
        subprocess.run(
            ["bsdtar", "-xOf", iso, "boot/initramfs-virt"],
            stdout=output, check=True, timeout=30,
        )
        # An uncompressed newc archive must start on a four-byte boundary.
        output.write(b"\0" * (-output.tell() % 4))
        output.flush()
        subprocess.run(
            ["bsdtar", "--format=newc", "-cf", "-", "-C", ROOT / "images/alpine",
             "smoke-init"],
            stdout=output, check=True, timeout=30,
        )
    return kernel, initrd


def check_reply(line, challenge, kernel_release):
    fields = line.split()
    if (not challenge or not kernel_release or len(fields) != 6
            or fields[1:5] != [challenge, b"Linux", b"aarch64", kernel_release]
            or not BOOT_ID.fullmatch(fields[5])):
        raise ValueError(f"Unexpected serial reply: {line.decode(errors='replace')}")
    return kernel_release.decode(), fields[5].decode()


def boot(command, run_dir, timeout):
    with (run_dir / "serial.log").open("wb") as serial, (run_dir / "qemu.log").open("wb") as errors:
        started = time.monotonic()
        deadline = started + timeout
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=errors, bufsize=0) as vm:
            challenge = kernel_release = reply = None
            powered_down = False
            pending = b""
            try:
                with selectors.DefaultSelector() as events:
                    events.register(vm.stdout, selectors.EVENT_READ)
                    while events.select(max(0, deadline - time.monotonic())):
                        chunk = os.read(vm.stdout.fileno(), 4096)
                        if not chunk:
                            break
                        serial.write(chunk)
                        lines = (pending + chunk).split(b"\n")
                        pending = lines.pop()
                        for raw in lines:
                            line = raw.removesuffix(b"\r")
                            banner = re.search(rb"Linux version (\S+)", line)
                            if banner:
                                kernel_release = banner[1]
                            if line == b"FUT_READY" and challenge is None:
                                challenge = secrets.token_hex(16).encode()
                                vm.stdin.write(challenge + b"\n")
                            if line.startswith(b"FUT_REPLY "):
                                reply = check_reply(line, challenge, kernel_release)
                            if b"reboot: Power down" in line:
                                powered_down = True
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"Guest exceeded the {timeout}s deadline")
                    else:
                        raise TimeoutError(f"Guest exceeded the {timeout}s deadline")
                vm.wait(timeout=max(0, deadline - time.monotonic()))
                if vm.returncode:
                    raise ValueError(f"QEMU exited with status {vm.returncode}")
                if reply is None:
                    raise ValueError("QEMU exited without a verified guest reply")
                if not powered_down:
                    raise ValueError("QEMU exited without Linux reporting power-down")
                return reply, time.monotonic() - started
            finally:
                if vm.poll() is None:
                    vm.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--accel", choices=CPUS, default="tcg")
    parser.add_argument("--qemu", default="qemu-system-aarch64", help="QEMU executable")
    parser.add_argument("--timeout", type=int, default=45, help="VM timeout in seconds")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if shutil.which(args.qemu) is None:
        parser.error(f"Cannot execute {args.qemu}. Install QEMU or pass --qemu.")

    work = ROOT / ".work"
    runs = work / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix=f"{args.accel}-", dir=runs))
    print(f"Run logs: {run_dir}", flush=True)
    try:
        iso = fetch_iso(work / "images")
        with tempfile.TemporaryDirectory(dir=run_dir) as temporary:
            kernel, initrd = prepare_boot_files(iso, Path(temporary))
            command = [
                args.qemu, "-machine", "virt", "-accel", args.accel, "-cpu",
                CPUS[args.accel], "-m", "256M", "-smp", "1",
                "-display", "none", "-monitor", "none", "-serial", "stdio",
                "-nic", "none", "-no-reboot",
                "-kernel", kernel, "-initrd", initrd,
                "-append", "console=ttyAMA0,115200 rdinit=/smoke-init loglevel=7 panic=1",
            ]
            (release, boot_id), elapsed = boot(command, run_dir, args.timeout)
    except (OSError, EOFError, ValueError, subprocess.SubprocessError) as error:
        print(f"Boot smoke test failed: {error}", file=sys.stderr)
        return 1
    print(f"PASS ({args.accel}): Linux {release} aarch64, boot ID {boot_id}, {elapsed:.3f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
