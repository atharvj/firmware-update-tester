import json
from pathlib import Path

import pytest

from slot_evidence import Layout, PhaseMismatch, check_layout, validate_cut


@pytest.mark.parametrize("phase,counts,after", [
    ("pre-write", (0, 0), "base"),
    ("early-write", (8, 8), "partial"),
    ("early-write", (23, 22), "partial"),
    ("late-write", (64, 64), "partial"),
    ("late-write", (79, 78), "partial"),
    ("installed", (96, 96), "target"),
])
def test_accepts_disk_evidence_for_requested_phase(phase, counts, after):
    validate_cut(phase, counts, "base", after, "target")


@pytest.mark.parametrize("phase,counts,after", [
    ("pre-write", (2, 2), "partial"),
    ("pre-write", (0, 0), "partial"),
    ("early-write", (0, 0), "base"),
    ("early-write", (24, 23), "partial"),
    ("early-write", (10, 8), "target"),
    ("late-write", (63, 63), "partial"),
    ("late-write", (96, 96), "target"),
    ("installed", (95, 95), "partial"),
    ("installed", (96, 96), "partial"),
])
def test_rejects_wrong_phase_even_with_install_activity(phase, counts, after):
    with pytest.raises(PhaseMismatch, match=f"Requested {phase}"):
        validate_cut(phase, counts, "base", after, "target")


def test_fixture_metadata_validates_all_sample_hashes(tmp_path):
    path = tmp_path / "slot-evidence.json"
    data = {"schema": 1, "target_sha256": "a" * 64, "sample_sha256": ["b" * 64] * 96}
    path.write_text(json.dumps(data))
    assert Layout.load(path).target_sha256 == data["target_sha256"]
    data["sample_sha256"][50] = "invalid"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="valid slot-evidence"):
        Layout.load(path)


def test_rejects_a_truncated_gpt_header(tmp_path):
    disk = Path(tmp_path / "bad.img")
    disk.write_bytes(bytes(512) + b"EFI PART")
    with pytest.raises(ValueError, match="Expected a GPT"):
        check_layout(disk)
