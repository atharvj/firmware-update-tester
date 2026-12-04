import json
from pathlib import Path
import subprocess
import sys

import pytest

from firmware_test import suite_exit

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
