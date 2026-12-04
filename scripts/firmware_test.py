"""Scenario selection, execution and validation reports."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import ab_update
import install_failures
import rollback
from qemu_guest import ROOT

DESCRIPTIONS = {
    "boot": ("alpine", "Alpine ARM64 replies over serial under TCG and powers off"),
    "boot-hvf": ("alpine", "Alpine ARM64 replies over serial under HVF and powers off"),
    "boot-wrong-reply": ("alpine", "Reject a malformed guest reply"),
    "boot-timeout": ("alpine", "Fail and clean up when the guest misses its reply deadline"),
    "signed-update": ("legacy", "Reject an untrusted signer and boot a trusted update from B"),
    "healthy": ("health", "Confirm healthy v2 on B and keep it across two further boots"),
    "rollback": ("health", "Exhaust B's boot attempts after app startup failure and recover A"),
    "timeout": ("health", "Exhaust B's boot attempts after a socket timeout and recover A"),
    "missing-reboot": ("health", "Detect an unhealthy release that does not reboot"),
    "incorrect-rollback": ("health", "Detect unexpected health in a rollback test"),
    "interrupt-before-write": ("failure", "Cut QEMU before writing B and recover A"),
    "interrupt-early-write": ("failure", "Cut QEMU during early writes to B and recover A"),
    "interrupt-late-write": ("failure", "Cut QEMU during later writes to B and recover A"),
    "interrupt-after-install": ("failure", "Cut QEMU after successful installation and boot B"),
    "corrupted-bundle": ("failure", "Reject damaged verity data and keep A bootable"),
    "control-cut-too-early": ("failure", "Reject a pre-write cut when an early-write cut was requested"),
    "control-cut-too-late": ("failure", "Reject a completed install when a late-write cut was requested"),
    "network-interruption": ("unsupported", "Updates are read from attached media in a guest without networking"),
    "insufficient-storage": ("unsupported", "The reference path writes a fixed-size image to a provisioned slot"),
}
ARTIFACTS = ("factory.img", "u-boot.bin", "FUT_UPDATES.ext4")
REPEATED_HEALTH = ("healthy", "rollback")


def suite_exit(records, all_requested):
    states = {entry["status"] for entry in records}
    if "failed" in states:
        return 1
    if "skipped" in states or "passed" not in states:
        return 2
    if "unsupported" in states and not all_requested:
        return 2
    return 0


def terminal_report(report, root):
    for entry in report["results"]:
        recovery = entry["recovery_ms"]
        elapsed = "" if recovery is None else f" ({recovery / 1000:.3f}s recovery)"
        device = entry["active_partition"] or ""
        release = entry["final_version"] or ""
        identity = f" [{' '.join(filter(None, (release, device)))}]" if device or release else ""
        print(f"{entry['status'].upper():11} {entry['scenario']} #{entry['trial']}{identity}{elapsed}")
        print(f"  Expected {entry['expected']}")
        print(f"  Observed {entry['actual']}")
        if entry["observed_phase"]:
            print(f"  Phase {entry['observed_phase']}"
                  f" · app {entry['application_health'] or 'n/a'}"
                  f" · data {entry['persistent_data_integrity'] or 'n/a'}")
        if entry["evidence"].get("control_detection"):
            print(f"  Control {entry['evidence']['control_detection']}")
        if entry["logs"]:
            print(f"  Logs {entry['logs']}/")
    counts = {name: sum(e["status"] == name for e in report["results"])
              for name in ("passed", "failed", "skipped", "unsupported")}
    print(" · ".join(f"{count} {name}" for name, count in counts.items()))
    print(f"Logs and JSON report in {root}")


def boot_case(qemu, directory, name, record):
    root = ROOT
    args = ["--accel", "hvf" if name == "boot-hvf" else "tcg"]
    expected_error = None
    if name in ("boot-wrong-reply", "boot-timeout"):
        root = directory / "control"
        (root / "scripts").mkdir(parents=True)
        (root / "images/alpine").mkdir(parents=True)
        (root / ".work").mkdir()
        cache = ROOT / ".work/images"
        cache.mkdir(parents=True, exist_ok=True)
        (root / ".work/images").symlink_to(cache, target_is_directory=True)
        shutil.copyfile(ROOT / "scripts/boot-smoke.py", root / "scripts/boot-smoke.py")
        init = (ROOT / "images/alpine/smoke-init").read_text()
        if name == "boot-wrong-reply":
            init = init.replace('"$challenge"', '"wrong-$challenge"', 1)
            expected_error = "Unexpected serial reply: FUT_REPLY wrong-"
        else:
            init = init.replace("IFS= read -r challenge\n", "IFS= read -r challenge\nbusybox sleep 60\n")
            args += ["--timeout", "8"]
            expected_error = "Guest exceeded the 8s deadline"
        target = root / "images/alpine/smoke-init"
        target.write_text(init)
        target.chmod(0o755)
    command = [sys.executable, str(root / "scripts/boot-smoke.py"), "--qemu", qemu, *args]
    output = directory / "host.log"
    with output.open("w") as log, subprocess.Popen(
        command, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
    ) as vm:
        try:
            status = vm.wait(timeout=300)
        finally:
            if vm.poll() is None:
                os.killpg(vm.pid, signal.SIGKILL)
    log = output.read_text()
    paths = re.search(r"^Run logs: (.+)$", log, re.MULTILINE)
    if paths:
        vm_logs = Path(paths[1])
        for filename in ("serial.log", "qemu.log"):
            if (vm_logs / filename).exists():
                shutil.copyfile(vm_logs / filename, directory / filename)
    if expected_error:
        if status != 1 or expected_error not in log:
            raise ValueError(f"Boot control failed with exit {status}: {log.strip()}")
        record.update(observed_phase="alpine-negative-control", actual=expected_error)
    else:
        result = re.search(r"^PASS \([a-z]+\): Linux (\S+) aarch64, boot ID ([a-f0-9-]+)", log,
                           re.MULTILINE)
        if status != 0 or not result:
            raise ValueError(f"Alpine smoke failed with exit {status}: {log.strip()}")
        record.update(observed_phase="boot", final_version=result[1], actual="Verified ARM64 serial reply")
        record["evidence"] = {"boot_id": result[2]}


def run_trial(kind, name, qemu, artifacts, directory, record):
    if kind == "alpine":
        boot_case(qemu, directory, name, record)
    elif kind == "legacy":
        record.update(ab_update.verify_update(qemu, "tcg", artifacts, directory))
        record["observed_phase"] = "signature-verification-and-reboot"
    elif kind == "health":
        evidence = record["evidence"] = {"boots": []}
        rollback.run_trial(qemu, artifacts, directory, name, evidence)
        boot = evidence["boots"][-1]
        control = evidence.get("control_detection")
        record.update(
            observed_phase="boot-health",
            actual=control or f"Verified release {boot['release']} on slot {boot['slot']}",
            recovery_ms=evidence.get("automatic_recovery_ms"), final_version=boot["release"],
            active_partition=f"/dev/{boot['root']}",
            application_health="healthy" if boot["result"] == "ok" else "unhealthy",
            persistent_data_integrity="verified" if name != "missing-reboot" else None,
        )
    else:
        install_failures.run_trial(qemu, artifacts, directory, name, record)


def reason_to_skip(name, kind, qemu, artifacts):
    if kind == "unsupported":
        return "unsupported", DESCRIPTIONS[name][1]
    if name == "boot-hvf" and sys.platform != "darwin":
        return "unsupported", "HVF is available on macOS"
    if qemu is None:
        return "skipped", "Install qemu-system-aarch64 or specify --qemu"
    if kind != "alpine":
        needed = ARTIFACTS + (("slot-evidence.json",) if kind == "failure" else ())
        missing = [name for name in needed if not (artifacts / name).is_file()]
        if missing:
            return "skipped", f"Missing {', '.join(missing)} in {artifacts}; see docs/build-and-test.md"
    return None


def run_suite(args):
    artifacts = args.artifacts.resolve()
    legacy = args.legacy_artifacts.resolve()
    cases = DESCRIPTIONS if args.all else (args.scenario,)
    executable = shutil.which(args.qemu)
    qemu = str(Path(executable).absolute()) if executable else None
    if args.output is None:
        base = ROOT / ".work/validation-runs"
        base.mkdir(parents=True, exist_ok=True)
        output = Path(tempfile.mkdtemp(prefix="run-", dir=base))
    else:
        output = args.output.resolve()
        output.mkdir(parents=True)
    print(f"Run directory {output}", flush=True)
    report = {
        "schema": 1, "started_at": datetime.now(timezone.utc).isoformat(),
        "platform": sys.platform, "results": [],
    }
    temporary_report = output / ".report.json.tmp"
    for name in cases:
        kind, expected = DESCRIPTIONS[name]
        inputs = legacy if kind == "legacy" else artifacts
        skipped = reason_to_skip(name, kind, qemu, inputs)
        repeat = args.trials if not args.all or kind == "failure" or name in REPEATED_HEALTH else 1
        for trial in range(1, 1 + (1 if skipped else repeat)):
            record = {
                "scenario": name, "trial": trial, "status": None, "observed_phase": None,
                "expected": expected, "actual": None, "recovery_ms": None, "final_version": None,
                "active_partition": None, "application_health": None, "persistent_data_integrity": None,
                "logs": None, "evidence": {},
            }
            if skipped:
                record["status"], record["actual"] = skipped
            else:
                directory = output / f"{name}-{trial}"
                directory.mkdir()
                record["logs"] = directory.name
                print(f"Running {name} #{trial}", flush=True)
                started = time.monotonic()
                try:
                    run_trial(kind, name, qemu, inputs, directory, record)
                except (ValueError, OSError, EOFError, subprocess.SubprocessError) as error:
                    record.update(status="failed", actual=str(error))
                else:
                    record["status"] = "passed"
                record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
            report["results"].append(record)
            temporary_report.write_text(json.dumps(report, indent=2) + "\n")
            temporary_report.replace(output / "report.json")
    terminal_report(report, output)
    return suite_exit(report["results"], args.all)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="list scenarios")
    run = commands.add_parser("run", help="run a scenario or the supported guest suite")
    run.add_argument("scenario", nargs="?", choices=DESCRIPTIONS)
    run.add_argument("--all", action="store_true", help="run all supported guest scenarios")
    run.add_argument("--trials", type=int, default=None,
                     help="repeat an individual test, or write-phase and repeated health tests in --all")
    run.add_argument("--qemu", default="qemu-system-aarch64")
    run.add_argument("--artifacts", type=Path, default=ROOT / ".work/failure-artifacts")
    run.add_argument("--legacy-artifacts", type=Path, default=ROOT / ".work/ab-artifacts")
    run.add_argument("--output", type=Path, help="new directory for the report and logs")
    show = commands.add_parser("report", help="render a saved validation report")
    show.add_argument("path", type=Path)
    show.add_argument("--format", choices=("terminal", "json"), default="terminal")
    args = parser.parse_args()
    if args.command == "list":
        for name, (kind, description) in DESCRIPTIONS.items():
            label = " [unsupported]" if kind == "unsupported" else ""
            print(f"{name + label:36} {description}")
        return 0
    try:
        if args.command == "report":
            report = json.loads(args.path.read_text())
            if report.get("schema") != 1 or not isinstance(report.get("results"), list):
                parser.error("Expected a v1 validation report")
            if args.format == "json":
                print(json.dumps(report, indent=2))
            else:
                terminal_report(report, args.path.parent)
            return 0
        if bool(args.scenario) == args.all:
            parser.error("Choose one scenario or --all")
        if args.trials is None:
            args.trials = 3 if args.all else 1
        if args.trials < 1:
            parser.error("--trials must be positive")
        return run_suite(args)
    except (OSError, ValueError, KeyError, AttributeError) as error:
        parser.error(str(error))
