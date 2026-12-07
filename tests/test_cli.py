import json
from pathlib import Path
import subprocess
import sys

import pytest

from firmware_test import ARTIFACTS, reason_to_skip, suite_exit

CLI = Path(__file__).resolve().parents[1] / "firmware-test"


@pytest.mark.parametrize("states,all_requested,expected", [
    (["passed"], False, 0),
    (["passed", "unsupported"], True, 0),
    (["passed", "skipped"], True, 2),
    (["failed", "skipped"], True, 1),
    (["unsupported"], False, 2),
])
def test_exit_code_rejects_incomplete_supported_validation(states, all_requested, expected):
    assert suite_exit([{"status": state} for state in states], all_requested) == expected


def cli(*args):
    return subprocess.run([sys.executable, CLI, *args], capture_output=True, text=True, timeout=10)


def test_list_marks_network_scenario_as_unsupported():
    result = cli("list")
    assert result.returncode == 0
    assert "network-interruption [unsupported]" in result.stdout
    assert "interrupt-early-write" in result.stdout
    assert "can-out-of-order" in result.stdout


def test_missing_qemu_records_skip_and_returns_nonzero(tmp_path):
    output = tmp_path / "report"
    result = cli("run", "boot", "--qemu", str(tmp_path / "missing"), "--output", str(output))
    assert result.returncode == 2
    report = json.loads((output / "report.json").read_text())
    assert report["schema"] == 1
    assert report["results"][0]["status"] == "skipped"
    assert report["results"][0]["final_version"] is None
    assert "Install qemu-system-aarch64" in report["results"][0]["actual"]
    rendered = cli("report", str(output / "report.json"), "--format", "json")
    assert rendered.returncode == 0
    assert json.loads(rendered.stdout) == report


def test_cannot_request_one_scenario_and_all():
    result = cli("run", "boot", "--all")
    assert result.returncode == 2
    assert "Choose one scenario or --all" in result.stderr


def test_terminal_report_exposes_the_phase_and_recovery_checks():
    example = CLI.parent / "examples/early-interruption.json"
    result = cli("report", str(example))
    assert result.returncode == 0
    assert "Expected Cut QEMU during early writes to B and recover A" in result.stdout
    assert "Phase early-write" in result.stdout
    assert "app healthy" in result.stdout
    assert "data verified" in result.stdout
    assert "/dev/vda2" in result.stdout
    assert "slot A" in result.stdout
    assert "QEMU restart to verified boot" in result.stdout


def test_demo_selects_the_named_failure(tmp_path):
    output = tmp_path / "output"
    result = cli("demo", "corruption", "--qemu", str(tmp_path / "missing"), "--output", str(output))
    assert result.returncode == 2
    record = json.loads((output / "report.json").read_text())["results"][0]
    assert record["scenario"] == "corrupted-bundle"


def test_html_report_escapes_guest_output(tmp_path):
    sample = json.loads((CLI.parent / "examples/early-interruption.json").read_text())
    sample["results"][0]["actual"] = "<script>alert(1)</script>"
    report = tmp_path / "untrusted.json"
    report.write_text(json.dumps(sample))
    result = cli("report", str(report), "--format", "html")
    assert result.returncode == 0
    assert "<script>" not in result.stdout
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in result.stdout
    assert "QEMU restart to verified boot" in result.stdout


def test_existing_run_output_is_preserved(tmp_path):
    result = cli("run", "boot", "--output", str(tmp_path))
    assert result.returncode == 2
    assert "Choose a new directory for --output" in result.stderr


def test_unknown_scenario_points_to_list():
    result = cli("run", "no-such-failure")
    assert result.returncode == 2
    assert "firmware-test list" in result.stderr


def test_can_requires_new_fixtures_without_disabling_original_scenarios(tmp_path):
    for name in ARTIFACTS:
        (tmp_path / name).touch()
    metadata = tmp_path / "slot-evidence.json"
    metadata.write_text('{"schema": 1}')
    reason, message = reason_to_skip("can-missing", "health", "qemu", tmp_path)
    assert reason == "unsupported" and "predate virtual CAN" in message
    assert reason_to_skip("healthy", "health", "qemu", tmp_path) is None
    metadata.write_text('{"schema": 1, "socketcan_protocol": 1}')
    assert reason_to_skip("can-missing", "health", "qemu", tmp_path) is None
