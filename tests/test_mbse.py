from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import mbse
from firmware_test import DESCRIPTIONS
from report_view import html_report

ROOT = Path(__file__).resolve().parents[1]
MODEL_TOOL_AVAILABLE = mbse.TOOL.is_file() or bool(os.environ.get("FUT_SYSML"))
SAMPLE = ROOT / "examples/early-interruption.json"


@pytest.fixture
def trace_catalog():
    return {
        "requirements": {"FUT-004": {"id": "FUT-004", "name": "incompleteWrite",
                                     "criterion": "Incomplete B shall boot healthy A.",
                                     "components": ["bench.qemu.bootloader"]},
                         "FUT-011": {"id": "FUT-011", "name": "autonomousReset",
                                     "criterion": "A hung candidate shall reset.",
                                     "components": []}},
        "cases": {"EarlyWriteInterruption": {"scenario": "interrupt-early-write",
                                            "requirements": {"FUT-004": ["verified"]}}},
        "checks": {"verified": [["active_partition", "eq", "/dev/vda2"],
                                ["evidence.samples_after_stop.payload", "min", 8]]},
        "deferred": {"FUT-011": "No watchdog in this guest."},
        "model": {"tool": "OpenSysML v0.13.0", "file": "test.sysml", "sha256": "unit-test"},
    }


def test_verification_passes_only_observed_requirements(trace_catalog):
    report = json.loads(SAMPLE.read_text())
    assessment = mbse.assess(trace_catalog, report)
    assert [r["status"] for r in assessment["requirements"]] == ["passed", "uncovered"]
    assert mbse.verification_exit(assessment) == 0
    assert mbse.verification_exit(assessment, strict_coverage=True) == 2


@pytest.mark.parametrize("raw_status,observed,expected,exit_code", [
    ("failed", "/dev/vda2", "failed", 1),
    ("passed", "/dev/vda3", "failed", 1),
    ("passed", None, "inconclusive", 2),
    ("skipped", "/dev/vda2", "not-run", 2),
    ("unsupported", "/dev/vda2", "not-run", 2),
])
def test_verify_handles_failures_and_absent_evidence(trace_catalog, raw_status, observed, expected, exit_code):
    report = json.loads(SAMPLE.read_text())
    trial = report["results"][0]
    trial["status"] = raw_status
    if observed is None:
        del trial["active_partition"]
    else:
        trial["active_partition"] = observed
    assessment = mbse.assess(trace_catalog, report)
    assert assessment["requirements"][0]["status"] == expected
    assert mbse.verification_exit(assessment) == exit_code


def test_missing_trial_stays_not_run_and_later_failure_is_visible(trace_catalog):
    report = json.loads(SAMPLE.read_text())
    missing = mbse.assess(trace_catalog, {"results": []})
    assert missing["requirements"][0]["status"] == "not-run"
    second = deepcopy(report["results"][0])
    second.update(trial=2, status="failed", actual="Guest never rebooted")
    report["results"].append(second)
    assessment = mbse.assess(trace_catalog, report)
    assert [t["status"] for t in assessment["requirements"][0]["verification"][0]["trials"]] == ["passed", "failed"]
    assert mbse.verification_exit(assessment) == 1


def test_html_shows_trace_and_escapes_untrusted_evidence(trace_catalog):
    report = json.loads(SAMPLE.read_text())
    report["results"][0]["actual"] = "<script>guest()</script>"
    assessment = mbse.assess(trace_catalog, report)
    assessment["source"] = {"file": SAMPLE.name, "sha256": "unit-test"}
    output = html_report(report, assessment)
    assert all(word in output for word in ("FUT-004", "EarlyWriteInterruption", "FUT-011", "Uncovered",
                                           "bench.qemu.bootloader", "&lt;script&gt;guest()"))
    assert "<script>" not in output


@pytest.mark.skipif(not MODEL_TOOL_AVAILABLE, reason="run scripts/fetch-sysml.sh to exercise OpenSysML")
def test_native_validator_and_missing_model_links(tmp_path):
    mapping = mbse.catalog(DESCRIPTIONS)
    assert len(mapping["requirements"]) == 11
    assert mapping["deferred"].keys() == {"FUT-011"}
    assert mapping["requirements"]["FUT-010"]["components"] == ["bench.qemu.bootloader"]
    model = tmp_path / "changed.sysml"
    original = mbse.MODEL.read_text()
    model.write_text(original.replace("FUT-011", "FUT-012"))
    with pytest.raises(ValueError, match="Missing modeled requirements: FUT-011"):
        mbse.catalog(DESCRIPTIONS, model=model)
    model.write_text(original.replace("port def Serial;", "port def Serial syntax-error;"))
    with pytest.raises(ValueError, match="OpenSysML exited"):
        mbse.catalog(DESCRIPTIONS, model=model)
    procedures = tmp_path / "changed.json"
    manifest = json.loads(mbse.PROCEDURES.read_text())
    del manifest["procedures"]["MissingKernel"]
    procedures.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="Requirements without verification coverage: FUT-010"):
        mbse.catalog(DESCRIPTIONS, procedures=procedures)


@pytest.mark.skipif(not MODEL_TOOL_AVAILABLE, reason="run scripts/fetch-sysml.sh to exercise OpenSysML")
def test_existing_partial_report_does_not_present_complete_coverage():
    result = subprocess.run([sys.executable, ROOT / "firmware-test", "verify", SAMPLE, "--format", "json"],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 2, result.stderr
    trace = json.loads(result.stdout)
    assert trace["source"]["file"] == SAMPLE.name
    assert "not-run" in {row["status"] for row in trace["requirements"]}
