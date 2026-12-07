#!/usr/bin/env python3
"""Exercise guest-confirmed installs and bootloader-driven rollback."""

import argparse
import json
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

from qemu_guest import ROOT, SLOTS, env, guest, identity, login, mount_media
from qemu_guest import observe_boot, prepare_device, require

CAN_SCENARIOS = {
    # Minimum and maximum gate duration in milliseconds; the margin allows guest scheduling overhead.
    "can-healthy": ("normal", None, 300, 1700, 4),
    "can-missing": ("missing", "can-startup-timeout", 600, 1700, 0),
    "can-invalid": ("invalid", "can-malformed", 0, 600, 0),
    "can-duplicate": ("duplicate", "can-duplicate", 90, 600, 1),
    "can-out-of-order": ("out-of-order", "can-out-of-order", 90, 600, 1),
    "can-delayed": ("delayed", "can-stale", 400, 900, 1),
    "can-unhealthy": ("unhealthy", "can-unhealthy", 0, 600, 0),
    "can-other-id": ("other-id", "can-startup-timeout", 600, 1700, 0),
    "can-short-frame": ("short", "can-malformed", 0, 600, 0),
}
SCENARIOS = {
    "healthy": ("healthy", "2.0.0", None),
    "rollback": ("startup-failure", "2.1.0", "application-exited"),
    "timeout": ("unresponsive", "2.2.0", "heartbeat-timeout"),
    "data-mount-failure": ("healthy", "2.0.0", "data-mount"),
    "missing-slot-kernel": ("healthy", "2.0.0", None),
    "missing-reboot": ("missing-reboot", "2.3.0", "application-exited"),
    "incorrect-rollback": ("healthy", "2.0.0", "application-exited"),
    **{name: ("healthy", "2.0.0", case[1]) for name, case in CAN_SCENARIOS.items()},
}
HEALTH_LINE = (
    rb"^FUT_HEALTH result=(ok|fail) reason=([a-z-]+) slot=([AB]) root=(vda[23]) "
    rb"release=([\d.]+) boot_id=([a-f\d-]{36}) elapsed_ms=(\d+) cpu_us=(\d+) "
    rb"peak_rss_kib=(\d+)\r*\n"
)
CAN_LINE = (
    r"^FUT_CAN result=(ok|fail) reason=([a-z-]+) frames=(\d+) last_seq=(\d+) "
    r"elapsed_ms=(\d+) cpu_us=(\d+) peak_rss_kib=(\d+)$"
)
REBOOT_TIMEOUT = 8
BOOT_FAULTS = {"data-mount-failure": "etc/init.d/S20firmware-data", "missing-slot-kernel": "boot/Image"}


class MissingRecovery(ValueError):
    """An unhealthy boot never requested a recovery reboot."""


class HealthMismatch(ValueError):
    """A boot produced an unexpected health result."""


def observe_health(console, slot, version, attempts, events, fallback=False, missing_kernel=False):
    selection_log = observe_boot(console, slot, attempts)
    if fallback:
        require("FUT skip slot=B attempts=0" in selection_log,
                "U-Boot did not report skipping exhausted slot B")
        print("Automatic rollback: U-Boot skipped exhausted slot B", flush=True)
    if missing_kernel:
        require(re.search(r"(?:failed to load|file not found).*?/boot/Image", selection_log, re.I),
                "No observed U-Boot load failure for slot B's kernel")
        print("U-Boot could not load slot B's kernel and selected slot A", flush=True)
    started = time.monotonic()
    _, mount = console.expect(rb"^EXT4-fs \((vda[23])\): mounted filesystem")
    console.expect(rb"^VFS: Mounted root \(ext4 filesystem\)")
    diagnostics, match = console.expect(HEALTH_LINE)
    result, reason, chosen, root, release, boot_id, duration, cpu, rss = (
        value.decode() for value in match.groups()
    )
    require((chosen, root, release) == (slot, SLOTS[slot][0], version),
            f"Unexpected device health identity: {chosen}/{root}/{release}")
    require(mount[1].decode() == root, f"Kernel mounted {mount[1]!r}, health reported {root}")
    require(all(boot_id != event["boot_id"] for event in events), "Linux reused a boot ID")
    event = {
        "slot": slot, "root": root, "release": release, "boot_id": boot_id,
        "attempts_at_boot": attempts, "result": result, "reason": reason,
        "health_ms": int(duration), "health_cpu_us": int(cpu), "health_peak_rss_kib": int(rss),
    }
    if can := re.search(CAN_LINE, diagnostics, re.MULTILINE):
        result_can, reason_can, frames, sequence, elapsed, cpu_can, rss_can = can.groups()
        event["can"] = {
            "result": result_can, "reason": reason_can, "frames": int(frames), "last_sequence": int(sequence),
            "elapsed_ms": int(elapsed), "cpu_us": int(cpu_can), "health_peak_rss_kib": int(rss_can),
        }
        peer = re.search(r"^FUT_CAN_PEER mode=([a-z-]+)$", diagnostics, re.MULTILINE)
        if peer:
            event["can"]["peer"] = peer[1]
        event["can"]["sent_ids"] = [
            int(value, 16) for value in re.findall(r"^FUT_CAN_TX id=([0-9a-f]+) dlc=", diagnostics, re.MULTILINE)
        ]
        print(f"SocketCAN on slot {slot}: {result_can} ({reason_can}), {frames} valid frames in {elapsed} ms",
              flush=True)
    events.append(event)
    health = "application healthy" if result == "ok" else f"health check failed ({reason})"
    print(f"Linux {release} on slot {slot} (/dev/{root}): {health} "
          f"in {duration} ms", flush=True)
    return event, started


def verify_result(event, expected_failure):
    expected = ("ok", "none") if expected_failure is None else ("fail", expected_failure)
    observed = event["result"], event["reason"]
    if observed != expected:
        raise HealthMismatch(f"Expected health {expected}, observed {observed}")


def check_healthy(console, event, order, a_left, b_left, marker=None):
    verify_result(event, None)
    login(console)
    require(identity(console, event["slot"], event["release"], show=False) == event["boot_id"],
            "Linux shell and boot health reported different boot IDs")
    state = env(console)
    require(state == {"BOOT_ORDER": order, "BOOT_A_LEFT": str(a_left), "BOOT_B_LEFT": str(b_left)},
            f"Unexpected post-confirmation U-Boot state: {state}")
    probe = console.check("/usr/sbin/fut-health probe")
    require(re.fullmatch(
        rf"FUT_PROBE result=ok reason=none slot={event['slot']} root={event['root']} "
        rf"release={re.escape(event['release'])} boot_id={event['boot_id']} "
        r"elapsed_ms=\d+ cpu_us=\d+ peak_rss_kib=\d+",
        probe,
    ), f"Independent application probe failed: {probe}")
    if marker is not None:
        require(console.check("cat /data/rollback-user-data") == marker,
                "Persistent user data changed during the update")
    event["linux_environment"] = state
    event["application_probe"] = probe


def watch_recovery(console, event):
    _, counters = console.expect(
        rb"^FUT_FAILURE_ENV\r*\nBOOT_ORDER=B A\r*\nBOOT_A_LEFT=3\r*\n"
        rb"BOOT_B_LEFT=(\d+)\r*\n",
    )
    require(int(counters[1]) == event["attempts_at_boot"],
            "Guest Linux and U-Boot disagree on the failed slot's attempt count")
    event["linux_environment"] = {
        "BOOT_ORDER": "B A", "BOOT_A_LEFT": "3", "BOOT_B_LEFT": counters[1].decode(),
    }
    try:
        console.expect(rb"^reboot: Restarting system", timeout=REBOOT_TIMEOUT)
    except TimeoutError as error:
        raise MissingRecovery(f"No guest reboot within {REBOOT_TIMEOUT} seconds") from error


def check_can(event, scenario):
    peer, failure, minimum, maximum, frames = CAN_SCENARIOS[scenario]
    observation = event.get("can")
    require(observation is not None, f"No SocketCAN evidence on slot {event['slot']}")
    require(observation.get("peer") == peer, f"SocketCAN test peer did not start: {observation}")
    if scenario == "can-other-id":
        require(observation["sent_ids"] == [0x322, 0x322], f"Unrelated CAN traffic was not observed: {observation}")
    expected = ("fail", failure) if failure else ("ok", "none")
    require((observation["result"], observation["reason"]) == expected and observation["frames"] == frames,
            f"Unexpected SocketCAN result: {observation}")
    require(minimum <= observation["elapsed_ms"] <= maximum, f"Unexpected SocketCAN latency: {observation}")
    if failure is None:
        require(observation["last_sequence"] == 1, f"CAN sequence did not wrap as expected: {observation}")


def run_trial(qemu, artifacts, trial_dir, scenario, record):
    bundle, version, failure = SCENARIOS[scenario]
    events = record["boots"]
    prepare_device(artifacts, trial_dir)
    marker = secrets.token_hex(16)
    with guest(qemu, "tcg", artifacts, trial_dir, scenario, timeout=150) as console:
        factory, _ = observe_health(console, "A", "1.0.0", 2, events)
        check_healthy(console, factory, "A B", 3, 0)
        console.check(
            "grep -q '^/dev/vda4 /data ext4 ' /proc/mounts && "
            f"printf '%s\\n' {marker} > /data/rollback-user-data && sync"
        )
        if scenario in CAN_SCENARIOS:
            console.check("test -x /usr/bin/fut-can-device && "
                          "printf '%s\\n' vcan0 > /etc/fut-can.conf && "
                          "printf '%s\\n' normal > /etc/fut-can-source && sync")
        else:
            require("can" not in factory, "The optional CAN gate ran on a default boot")
        mount_media(console)
        status, install = console.install(bundle)
        require(status == 0 and "Verified inline signature by " in install,
                f"Expected a verified RAUC installation (exit {status}):\n{install}")
        require(env(console) == {"BOOT_ORDER": "B A", "BOOT_A_LEFT": "3", "BOOT_B_LEFT": "3"},
                "RAUC did not activate slot B with three attempts")
        if scenario in CAN_SCENARIOS:
            mode = CAN_SCENARIOS[scenario][0]
            # The signed root stays intact through installation. Configure only the disposable
            # guest's peer after RAUC installed the candidate; never change U-Boot state.
            console.check("mkdir -p /mnt/fut-fault && mount -t ext4 /dev/vda3 /mnt/fut-fault && "
                          "test -x /mnt/fut-fault/usr/bin/fut-can-device && "
                          "printf '%s\\n' vcan0 > /mnt/fut-fault/etc/fut-can.conf && "
                          f"printf '%s\\n' {mode} > /mnt/fut-fault/etc/fut-can-source && "
                          "sync && umount /mnt/fut-fault")
            record.update(can_peer_mode=mode, signed_install=True)
            print(f"Configured slot B's virtual CAN peer: {mode}", flush=True)
        if scenario in BOOT_FAULTS:
            relative = BOOT_FAULTS[scenario]
            target = f"/mnt/fut-fault/{relative}"
            # Mutate only the candidate root within this disposable guest disk.
            console.check("mkdir -p /mnt/fut-fault && mount -t ext4 /dev/vda3 /mnt/fut-fault && "
                          f"test -f {target} && mv {target} /mnt/fut-fault/.fut-disabled && "
                          f"test ! -e {target} && sync && umount /mnt/fut-fault")
            record["fault_removed_from_slot_b"] = f"/{relative}"
            print(f"Fault injected: disabled /{relative} on slot B", flush=True)
        reboot_requested = time.monotonic()
        print("Signed update activated on slot B; rebooting into the new release", flush=True)
        console.send("reboot")
        console.expect(rb"^reboot: Restarting system")

        if scenario == "missing-slot-kernel":
            recovered, _ = observe_health(console, "A", "1.0.0", 2, events, missing_kernel=True)
            check_healthy(console, recovered, "B A", 3, 3, marker)
            record["bootloader_load_failure"] = True
            console.power_off()
            return

        if scenario in ("healthy", "can-healthy"):
            for boot in range(3):
                updated, _ = observe_health(console, "B", version, 2, events)
                check_healthy(console, updated, "B A", 3, 3, marker)
                if scenario == "can-healthy":
                    check_can(updated, scenario)
                else:
                    require("can" not in updated, "CAN must stay opt-in")
                if boot < 2:
                    console.send("reboot")
                    console.expect(rb"^reboot: Restarting system")
        else:
            # From the first B boot through recovery, use only serial observations.
            recovery_started = None
            for attempts in (2, 1, 0):
                updated, started = observe_health(console, "B", version, attempts, events)
                if recovery_started is None:
                    recovery_started = started
                try:
                    verify_result(updated, failure)
                    if failure == "heartbeat-timeout":
                        require(updated["health_ms"] >= 2000, "The app timeout fired too early")
                    if scenario in CAN_SCENARIOS:
                        check_can(updated, scenario)
                    watch_recovery(console, updated)
                except HealthMismatch as error:
                    if scenario != "incorrect-rollback" or updated["result"] != "ok":
                        raise
                    check_healthy(console, updated, "B A", 3, 3, marker)
                    record["control_detection"] = str(error)
                    break
                except MissingRecovery as error:
                    if scenario != "missing-reboot":
                        raise
                    login(console)
                    require(identity(console, "B", version) == updated["boot_id"],
                            "Missing-reboot control unexpectedly restarted")
                    require(env(console) == updated["linux_environment"],
                            "Missing-reboot control changed boot state")
                    record["control_detection"] = str(error)
                    break
            else:
                recovered, _ = observe_health(console, "A", "1.0.0", 2, events, fallback=True)
                confirmed_at = time.monotonic()
                record["automatic_recovery_ms"] = round((confirmed_at - recovery_started) * 1000)
                record["upgrade_reboot_to_recovery_ms"] = round((confirmed_at - reboot_requested) * 1000)
                check_healthy(console, recovered, "B A", 3, 0, marker)
                if scenario in CAN_SCENARIOS:
                    check_can(recovered, "can-healthy")
                record["unsuccessful_boots"] = sum(
                    boot["slot"] == "B" and boot["result"] == "fail" for boot in events
                )
            if scenario in ("missing-reboot", "incorrect-rollback"):
                require("control_detection" in record, "Rollback check missed the negative control")
        console.power_off()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=("all", *SCENARIOS), default="all")
    parser.add_argument("--trials", type=int, default=3, help="runs for healthy and rollback")
    parser.add_argument("--qemu", default="qemu-system-aarch64")
    parser.add_argument("--artifacts", type=Path, default=ROOT / ".work/health-artifacts")
    args = parser.parse_args()
    if args.trials < 1:
        parser.error("--trials must be positive")
    if not shutil.which(args.qemu):
        parser.error(f"Cannot execute {args.qemu}. Install QEMU or pass --qemu.")
    artifacts = args.artifacts.resolve()
    for name in ("u-boot.bin", "factory.img", "FUT_UPDATES.ext4"):
        if not (artifacts / name).is_file():
            parser.error(f"Missing {name} in {artifacts}. Assemble with --health first.")

    root = ROOT / ".work/rollback-runs"
    root.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="tcg-", dir=root))
    print(f"Run logs and report: {run_dir}", flush=True)
    scenarios = SCENARIOS if args.scenario == "all" else (args.scenario,)
    results = []
    for scenario in scenarios:
        count = args.trials if scenario in ("healthy", "rollback") else 1
        for index in range(1, count + 1):
            tag = f"{scenario}-{index}"
            trial_dir = run_dir / tag
            trial_dir.mkdir()
            record = {"scenario": scenario, "trial": index, "boots": []}
            print(f"Running {tag}", flush=True)
            started = time.monotonic()
            try:
                run_trial(args.qemu, artifacts, trial_dir, scenario, record)
            except (EOFError, OSError, ValueError, subprocess.SubprocessError) as error:
                record["passed"] = False
                record["error"] = str(error)
                print(f"FAIL {tag}: {error}", file=sys.stderr)
            else:
                record["passed"] = True
                print(f"PASS {tag}", flush=True)
            record["trial_ms"] = round((time.monotonic() - started) * 1000)
            results.append(record)
            (run_dir / "report.json").write_text(json.dumps(results, indent=2) + "\n")
    passed = sum(record["passed"] for record in results)
    print(f"{passed}/{len(results)} trials passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
