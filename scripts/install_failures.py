"""Interrupt real RAUC installs and verify the rebooted system."""

import re
import secrets
import time

from qemu_guest import env, guest, identity, mount_media, prepare_device, require
from rollback import check_healthy, observe_health
from slot_evidence import Layout, MIB, PhaseMismatch, SLOT_BYTES, SLOT_OFFSET, WINDOWS
from slot_evidence import range_hash, validate_cut

SCENARIOS = {
    "interrupt-before-write": ("pre-write", "pre-write"),
    "interrupt-early-write": ("early-write", "early-write"),
    "interrupt-late-write": ("late-write", "late-write"),
    "interrupt-after-install": ("installed", "installed"),
    "corrupted-bundle": ("verity-rejection", None),
    "control-cut-too-early": ("pre-write", "early-write"),
    "control-cut-too-late": ("installed", "late-write"),
}
WRITE_LIMIT = 12 * MIB


def wait_for_write(console, disk, layout, phase, end_pattern):
    console.expect(rb"Copying image to rootfs\.1")
    lower, upper = WINDOWS[phase]
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if re.search(end_pattern, console.pending, re.MULTILINE):
            raise PhaseMismatch("Installation ended before the requested write cut")
        changed, matched = layout.observe(disk.fileno())
        if changed >= upper:
            raise PhaseMismatch(f"Missed {phase} window ({changed} sample blocks already changed)")
        if matched >= lower:
            return changed, matched
        console.pump(0.025)
    raise TimeoutError(f"Inactive slot did not reach the {phase} window")


def confirm_install(console, end_pattern):
    status, output = console.finish(end_pattern, timeout=90)
    require(status == 0 and re.search(r"Installing .* succeeded", output),
            f"RAUC did not finish successfully: {output}")
    require(env(console) == {"BOOT_ORDER": "B A", "BOOT_A_LEFT": "3", "BOOT_B_LEFT": "3"},
            "RAUC did not activate B with three attempts")


def run_trial(qemu, artifacts, run_dir, scenario, record):
    trigger, expected_cut = SCENARIOS[scenario]
    layout = Layout.load(artifacts / "slot-evidence.json")
    prepare_device(artifacts, run_dir)
    disk = run_dir / "device.img"
    layout.install_markers(disk)
    baseline = range_hash(disk, SLOT_OFFSET, SLOT_BYTES)
    evidence = record["evidence"] = {
        "baseline_sha256": baseline, "target_sha256": layout.target_sha256,
        "write_limit_bytes_per_second": WRITE_LIMIT, "boots": [],
    }
    events = evidence["boots"]
    marker = secrets.token_hex(16)

    with guest(qemu, "tcg", artifacts, run_dir, "install", timeout=135,
               write_limit=WRITE_LIMIT) as console:
        factory, _ = observe_health(console, "A", "1.0.0", 2, events)
        check_healthy(console, factory, "A B", 3, 0)
        console.check(
            "grep -q '^/dev/vda4 /data ext4 ' /proc/mounts && "
            f"printf '%s\\n' {marker} > /data/rollback-user-data && sync"
        )
        mount_media(console)
        bundle = "corrupted" if trigger == "verity-rejection" else "healthy"
        if trigger == "pre-write":
            console.check("touch /run/fut-hold-prewrite")
        started = time.monotonic()
        end_pattern = console.begin_install(bundle)

        if trigger == "verity-rejection":
            status, output = console.finish(end_pattern)
            corruption = re.search(r"verity: .*corrupted|verity.*(integrity|corruption)", output, re.IGNORECASE)
            require(status != 0 and "Verified inline signature by " in output and corruption,
                    f"Expected a verity rejection with a valid signature: {output}")
            evidence["install_exit"] = status
            evidence["verified_signature"] = True
            evidence["corruption_diagnostic"] = corruption.group()
            require(env(console) == {"BOOT_ORDER": "A B", "BOOT_A_LEFT": "3", "BOOT_B_LEFT": "0"},
                    "A rejected bundle changed boot state")
            print("Bundle signature verified; dm-verity rejected corrupted data", flush=True)
            console.power_off()
        else:
            log, _ = console.expect(rb"^FUT_INSTALL phase=pre-write\r*\n")
            require("Verified inline signature by " in log,
                    "RAUC did not verify a signature before its pre-install handler")
            evidence["preinstall_after_signature"] = True
            if trigger in WINDOWS:
                with disk.open("rb") as reader:
                    changed, matched = wait_for_write(console, reader, layout, trigger, end_pattern)
                evidence["samples_at_trigger"] = {"changed": changed, "payload": matched}
                evidence["rauc_progress"] = "Copying image to rootfs.1"
            elif trigger == "installed":
                confirm_install(console, end_pattern)
                require(identity(console, "A", "1.0.0") == factory["boot_id"],
                        "Guest rebooted before the post-install cut")
                evidence["install_exit"] = 0
            evidence["install_to_sigkill_ms"] = round((time.monotonic() - started) * 1000)
            console.terminate_abruptly()
            evidence["qemu_exit"] = console.vm.returncode
            require(trigger == "installed" or not re.search(end_pattern, console.pending, re.MULTILINE),
                    "RAUC exited before QEMU was terminated")

    with disk.open("rb") as reader:
        observation = layout.observe(reader.fileno())
    written = range_hash(disk, SLOT_OFFSET, SLOT_BYTES)
    evidence["slot_b_sha256"] = written
    evidence["samples_after_stop"] = {
        "changed": observation[0], "payload": observation[1], "total": len(layout.blocks),
    }
    validate_cut("pre-write" if trigger == "verity-rejection" else trigger,
                 observation, baseline, written, layout.target_sha256)
    record["observed_phase"] = trigger
    if trigger != "verity-rejection":
        print(f"QEMU interrupted during {trigger}: {observation[1]}/{len(layout.blocks)} "
              "slot B samples match the update", flush=True)
    if expected_cut is not None and expected_cut != trigger:
        try:
            validate_cut(expected_cut, observation, baseline, written, layout.target_sha256)
        except PhaseMismatch as error:
            evidence["control_detection"] = str(error)
        else:
            raise ValueError("The phase oracle accepted the deliberately wrong cut")

    recovery_started = time.monotonic()
    installed = trigger == "installed"
    slot = "B" if installed else "A"
    version = "2.0.0" if installed else "1.0.0"
    with guest(qemu, "tcg", artifacts, run_dir, "recovery", timeout=85) as console:
        boot, _ = observe_health(console, slot, version, 2, events)
        order = "B A" if installed else ("A" if trigger in WINDOWS else "A B")
        check_healthy(console, boot, order, 3, 3 if installed else 0, marker)
        record.update(
            recovery_ms=round((time.monotonic() - recovery_started) * 1000),
            final_version=version, active_partition=f"/dev/{boot['root']}",
            application_health="healthy", persistent_data_integrity="verified",
            actual=f"Booted healthy {version} from slot {slot} with the original data marker",
        )
        console.power_off()
