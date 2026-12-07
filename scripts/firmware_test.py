"""Test how an ARM64 Linux device recovers from a failed RAUC update."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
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
import mbse
import rollback
from qemu_guest import ROOT
import reference
from report_view import html_report, terminal_report, terminal_requirements

DESCRIPTIONS = {
    "boot": ("alpine", "Alpine ARM64 replies over serial under TCG and powers off"),
    "boot-hvf": ("alpine", "Alpine ARM64 replies over serial under HVF and powers off"),
    "boot-wrong-reply": ("alpine", "Reject a malformed guest reply"),
    "boot-timeout": ("alpine", "Fail and clean up when the guest misses its reply deadline"),
    "signed-update": ("legacy", "Reject an untrusted signer and boot a trusted update from B"),
    "healthy": ("health", "Confirm healthy v2 on B and keep it across two further boots"),
    "rollback": ("health", "Exhaust B's boot attempts after app startup failure and recover A"),
    "timeout": ("health", "Exhaust B's boot attempts after a socket timeout and recover A"),
    "data-mount-failure": ("health", "Withhold confirmation when only slot B cannot mount DATA"),
    "missing-slot-kernel": ("health", "Fall back to A when U-Boot cannot load B's kernel"),
    "missing-reboot": ("health", "Detect an unhealthy release that does not reboot"),
    "incorrect-rollback": ("health", "Detect unexpected health in a rollback test"),
    "can-healthy": ("health", "Confirm slot B after four fresh, in-order SocketCAN frames"),
    "can-missing": ("health", "Reject slot B when no CAN frames arrive and recover A"),
    "can-invalid": ("health", "Reject a malformed CAN payload and recover A"),
    "can-duplicate": ("health", "Reject a duplicate CAN sequence and recover A"),
    "can-out-of-order": ("health", "Reject an out-of-order CAN sequence and recover A"),
    "can-delayed": ("health", "Reject a late CAN heartbeat and recover A"),
    "can-unhealthy": ("health", "Reject an explicit unhealthy CAN status and recover A"),
    "can-other-id": ("health", "Ignore unrelated CAN traffic, time out and recover A"),
    "can-short-frame": ("health", "Reject an incorrect CAN frame length and recover A"),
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
RUNS = ROOT / ".work/validation-runs"
DEMOS = {
    "rollback": "rollback",
    "interruption": "interrupt-early-write",
    "can": "can-missing",
    "signature": "signed-update",
    "corruption": "corrupted-bundle",
}
SCENARIO_GROUPS = {
    "Guest smoke tests": ("boot", "boot-hvf"),
    "Signed updates and signature rejection": ("signed-update", "healthy"),
    "Boot faults and rollback": ("rollback", "timeout", "data-mount-failure", "missing-slot-kernel"),
    "Installation interruptions": ("interrupt-before-write", "interrupt-early-write",
                                  "interrupt-late-write", "interrupt-after-install"),
    "Corrupted payload": ("corrupted-bundle",),
    "SocketCAN health and rollback": tuple(rollback.CAN_SCENARIOS),
    "Harness controls": ("boot-wrong-reply", "boot-timeout", "missing-reboot", "incorrect-rollback",
                         "control-cut-too-early", "control-cut-too-late"),
    "Outside the reference fixture": ("network-interruption", "insufficient-storage"),
}


def suite_exit(records, all_requested):
    states = {entry["status"] for entry in records}
    if "failed" in states:
        return 1
    if "skipped" in states or "passed" not in states:
        return 2
    if "unsupported" in states and not all_requested:
        return 2
    return 0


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
            observed_phase="bootloader-fallback" if name == "missing-slot-kernel" else "boot-health",
            actual=control or f"Verified release {boot['release']} on slot {boot['slot']}",
            recovery_ms=evidence.get("automatic_recovery_ms"), final_version=boot["release"],
            active_partition=f"/dev/{boot['root']}",
            application_health="healthy" if boot["result"] == "ok" else "unhealthy",
            persistent_data_integrity="verified" if name != "missing-reboot" else None,
        )
        if "can" in boot:
            record["observed_phase"] = "can-boot-health"
            record["actual"] += f"; SocketCAN accepted {boot['can']['frames']} frames"
    else:
        install_failures.run_trial(qemu, artifacts, directory, name, record)


def reason_to_skip(name, kind, qemu, artifacts):
    if kind == "unsupported":
        return "unsupported", DESCRIPTIONS[name][1]
    if name == "boot-hvf" and sys.platform != "darwin":
        return "unsupported", "HVF is available on macOS"
    if qemu is None:
        return "skipped", "Install qemu-system-aarch64 or specify --qemu PATH (or set FUT_QEMU)"
    if kind != "alpine":
        needed = ARTIFACTS + (("slot-evidence.json",) if kind == "failure" else ())
        missing = [name for name in needed if not (artifacts / name).is_file()]
        if missing:
            return "skipped", (f"Missing {', '.join(missing)} in {artifacts}. "
                               "Run `firmware-test prepare` or select an existing fixture directory.")
    if name in rollback.CAN_SCENARIOS:
        layout = artifacts / "slot-evidence.json"
        if layout.is_file():
            try:
                metadata = json.loads(layout.read_text())
            except (OSError, ValueError) as error:
                return "skipped", f"Cannot read fixture metadata: {error}"
            if isinstance(metadata, dict) and metadata.get("socketcan_protocol") == 1:
                return None
        return "unsupported", "These fixtures predate virtual CAN. Prepare v0.4.0 or build from source."
    return None


def run_suite(args):
    prepared = args.reference or reference.REFERENCE
    if args.reference or prepared.is_dir():
        update_default, signature_default = prepared / "update", prepared / "signature"
    else:
        update_default, signature_default = ROOT / ".work/failure-artifacts", ROOT / ".work/ab-artifacts"
    artifacts = (args.artifacts or update_default).resolve()
    legacy = (args.legacy_artifacts or signature_default).resolve()
    cases = DESCRIPTIONS if args.all else (args.scenario,)
    executable = shutil.which(args.qemu)
    qemu = str(Path(executable).absolute()) if executable else None
    if args.output is None:
        RUNS.mkdir(parents=True, exist_ok=True)
        output = Path(tempfile.mkdtemp(prefix="run-", dir=RUNS))
    else:
        output = args.output.resolve()
        try:
            output.mkdir(parents=True)
        except FileExistsError as error:
            raise ValueError(f"Output already exists: {output}. Choose a new directory for --output.") from error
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
                    record.update(status="failed", actual=str(error) or type(error).__name__)
                else:
                    record["status"] = "passed"
                    if args.discard_disks:
                        for name_to_remove in ("device.img", "environment.img"):
                            try:
                                (directory / name_to_remove).unlink(missing_ok=True)
                            except OSError as error:
                                print(f"Could not discard {name_to_remove}: {error}", file=sys.stderr)
                record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
            report["results"].append(record)
            temporary_report.write_text(json.dumps(report, indent=2) + "\n")
            temporary_report.replace(output / "report.json")
    terminal_report(report, output)
    return suite_exit(report["results"], args.all)


def add_run_options(parser):
    parser.add_argument("--qemu", default=os.environ.get("FUT_QEMU", "qemu-system-aarch64"),
                        metavar="PATH", help="QEMU executable (default FUT_QEMU or qemu-system-aarch64)")
    parser.add_argument("--reference", type=Path, metavar="DIR", help="prepared reference (default .work/reference)")
    parser.add_argument("--artifacts", type=Path,
                        metavar="DIR", help="factory disk and signed health/failure fixtures")
    parser.add_argument("--legacy-artifacts", type=Path,
                        metavar="DIR", help="signed-update fixture directory")
    parser.add_argument("--output", type=Path, metavar="DIR", help="new directory for report and logs")
    parser.add_argument("--discard-disks", action="store_true",
                        help="keep reports and logs, remove disposable disk copies only for passing trials")


def read_report(path):
    raw = path.read_bytes()
    report = json.loads(raw)
    if (not isinstance(report, dict) or report.get("schema") != 1
            or not isinstance(report.get("results"), list)):
        raise ValueError("Expected a v1 validation report")
    return report, sha256(raw).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Run `firmware-test prepare`, then `firmware-test demo rollback`. "
        "Use `firmware-test list` to choose a scenario."
    ))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="list scenarios")
    setup = commands.add_parser("prepare", help="download, import, or build the reference fixtures")
    source = setup.add_mutually_exclusive_group()
    source.add_argument("--build", action="store_true", help="build locally instead of downloading")
    source.add_argument("--release", metavar="TAG", help=f"download this GitHub release (default {reference.RELEASE})")
    source.add_argument("--archive", type=Path, metavar="FILE", help="import a local .tar.gz reference archive")
    setup.add_argument("--sha256", metavar="DIGEST", help="expected SHA-256 for --archive")
    setup.add_argument("--output", type=Path, default=reference.REFERENCE, metavar="DIR",
                       help="fixture destination (default .work/reference)")
    run = commands.add_parser("run", help="run a scenario or the supported guest suite")
    run.add_argument("scenario", nargs="?", metavar="SCENARIO", help="name from `firmware-test list`")
    run.add_argument("--all", action="store_true", help="run all supported guest scenarios")
    run.add_argument("--trials", type=int, default=None,
                     help="repeat an individual test, or write-phase and repeated health tests in --all")
    add_run_options(run)
    demo = commands.add_parser("demo", help="run one real guest failure and show the outcome")
    demo.add_argument("example", choices=DEMOS, nargs="?", default="rollback",
                      help="failure to demonstrate (default rollback)")
    add_run_options(demo)
    show = commands.add_parser("report", help="render a saved validation report")
    show.add_argument("path", type=Path, nargs="?", help="JSON report (default most recent run)")
    show.add_argument("--format", choices=("terminal", "json", "html"), default="terminal")
    model = commands.add_parser("model", help="validate or render the SysML v2 model")
    model.add_argument("action", choices=("check", "diagram"))
    model.add_argument("--view", choices=("architecture", "lifecycle"), default="architecture",
                       help="diagram to render as Mermaid")
    verify = commands.add_parser("verify", help="trace actual guest evidence to system requirements")
    verify.add_argument("path", type=Path, help="validation report.json from a guest run")
    verify.add_argument("--format", choices=("terminal", "json", "html"), default="terminal")
    verify.add_argument("--strict-coverage", action="store_true", help="also require evidence for deferred requirements")
    args = parser.parse_args()
    if args.command == "list":
        for group, names in SCENARIO_GROUPS.items():
            print(f"{group}:")
            for name in names:
                kind, description = DESCRIPTIONS[name]
                label = " [unsupported]" if kind == "unsupported" else ""
                print(f"  {name + label:36} {description}")
            print()
        return 0
    try:
        if args.command == "model":
            if args.action == "diagram":
                print(mbse.render_view(args.view), end="")
            else:
                trace = mbse.catalog(DESCRIPTIONS)
                print(f"{trace['model']['tool']}: strict validation passed")
                print(f"{len(trace['requirements'])} requirements · {len(trace['cases'])} executable procedures "
                      f"· {len(trace['deferred'])} uncovered")
                for identifier, reason in trace["deferred"].items():
                    print(f"  {identifier}: {reason}")
            return 0
        if args.command == "verify":
            report, digest = read_report(args.path)
            trace = mbse.assess(mbse.catalog(DESCRIPTIONS), report)
            trace["source"] = {"file": args.path.name, "sha256": digest}
            if args.format == "json":
                print(json.dumps(trace, indent=2))
            elif args.format == "html":
                print(html_report(report, trace))
            else:
                terminal_requirements(trace)
            if any(trial["status"] == "failed" for trial in report["results"]):
                return 1
            return mbse.verification_exit(trace, args.strict_coverage)
        if args.command == "prepare":
            reference.prepare(args)
            return 0
        if args.command == "report":
            path = args.path or max(RUNS.glob("run-*/report.json"),
                                   key=lambda file: file.stat().st_mtime_ns, default=None)
            if path is None:
                parser.error("No saved report found. Run a scenario or provide the path to report.json.")
            report, _ = read_report(path)
            if args.format == "json":
                print(json.dumps(report, indent=2))
            elif args.format == "html":
                print(html_report(report))
            else:
                terminal_report(report, path.parent)
            return 0
        if args.command == "demo":
            args.scenario, args.trials, args.all = DEMOS[args.example], 1, False
        if bool(args.scenario) == args.all:
            parser.error("Choose one scenario or --all")
        if args.scenario is not None and args.scenario not in DESCRIPTIONS:
            parser.error(f"Unknown scenario: {args.scenario}. Run `firmware-test list`.")
        if args.trials is None:
            args.trials = 3 if args.all else 1
        if args.trials < 1:
            parser.error("--trials must be positive")
        return run_suite(args)
    except (OSError, ValueError, KeyError, AttributeError, subprocess.SubprocessError) as error:
        parser.error(str(error))
