"""Track actual slot B writes in the reference GPT disk."""

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import struct
import sys
from uuid import UUID

MIB = 1024 * 1024
BLOCK = 4096
SLOT_BYTES = 96 * MIB
SLOT_OFFSET = 231424 * 512
SLOT_UUID = UUID("f1500000-0000-4000-8100-000000000003")
MARKER = b"\xa5" * BLOCK
MARKER_SHA256 = sha256(MARKER).hexdigest()
WINDOWS = {"early-write": (8, 24), "late-write": (64, 80)}


class PhaseMismatch(ValueError):
    """The captured disk state disagrees with the requested cut phase."""


def check_layout(disk):
    with disk.open("rb") as stream:
        stream.seek(512)
        header = stream.read(512)
        if len(header) != 512 or header[:8] != b"EFI PART":
            raise ValueError("Expected a GPT virtual disk")
        table, count, size = struct.unpack_from("<QII", header, 72)
        if size < 128 or count < 3:
            raise ValueError("GPT has no slot B entry")
        stream.seek(table * 512 + 2 * size)
        entry = stream.read(48)
        if len(entry) != 48:
            raise ValueError("Truncated GPT slot B entry")
        first, last = struct.unpack_from("<QQ", entry, 32)
        if (entry[16:32] != SLOT_UUID.bytes_le or first * 512 != SLOT_OFFSET
                or (last - first + 1) * 512 != SLOT_BYTES
                or disk.stat().st_size < SLOT_OFFSET + SLOT_BYTES):
            raise ValueError("Factory disk slot B does not match the interruption fixture layout")


def range_hash(path, offset, length):
    digest = sha256()
    with path.open("rb") as stream:
        stream.seek(offset)
        while length:
            data = stream.read(min(MIB, length))
            if not data:
                raise ValueError(f"Short read at offset {stream.tell()} in {path}")
            digest.update(data)
            length -= len(data)
    return digest.hexdigest()


def sample_offsets():
    return range(MIB // 2, SLOT_BYTES, MIB)


@dataclass(frozen=True)
class Layout:
    target_sha256: str
    blocks: tuple[str, ...]

    @classmethod
    def load(cls, metadata):
        document = json.loads(metadata.read_text())
        if not isinstance(document, dict):
            raise ValueError("Expected a slot evidence object")
        target = document.get("target_sha256")
        blocks = document.get("sample_sha256")
        if (document.get("schema") != 1 or not isinstance(target, str)
                or not isinstance(blocks, list) or len(blocks) != len(sample_offsets())
                or any(not isinstance(item, str) or not re.fullmatch(r"[a-f0-9]{64}", item)
                       for item in [target, *blocks]) or MARKER_SHA256 in blocks):
            raise ValueError("Expected a valid slot-evidence.json from --failure assembly")
        return cls(target, tuple(blocks))

    def install_markers(self, disk):
        check_layout(disk)
        with disk.open("r+b", buffering=0) as stream:
            for offset in sample_offsets():
                if os.pwrite(stream.fileno(), MARKER, SLOT_OFFSET + offset) != BLOCK:
                    raise ValueError("Short write while preparing slot B markers")
            os.fsync(stream.fileno())

    def observe(self, fd):
        changed = 0
        matched = 0
        for offset, expected in zip(sample_offsets(), self.blocks):
            content = os.pread(fd, BLOCK, SLOT_OFFSET + offset)
            if len(content) != BLOCK:
                raise ValueError("Short read from a slot B progress block")
            changed += content != MARKER
            matched += sha256(content).hexdigest() == expected
        return changed, matched


def validate_cut(phase, observation, before, after, target):
    changed, matched = observation
    if phase == "pre-write":
        valid = (changed, matched) == (0, 0) and after == before and after != target
    elif phase == "installed":
        valid = changed == matched == len(sample_offsets()) and after == target and after != before
    else:
        lower, upper = WINDOWS[phase]
        valid = lower <= matched <= changed < upper and after not in (before, target)
    if not valid:
        raise PhaseMismatch(
            f"Requested {phase}, observed {changed} changed and {matched} payload blocks "
            f"(baseline={after == before}, complete={after == target})"
        )


def write_layout(payload, destination, socketcan=False):
    if payload.stat().st_size != SLOT_BYTES:
        raise ValueError("The expected slot image must fill the reference 96 MiB partition")
    with payload.open("rb") as stream:
        blocks = [sha256(os.pread(stream.fileno(), BLOCK, offset)).hexdigest()
                  for offset in sample_offsets()]
    if MARKER_SHA256 in blocks:
        raise ValueError("Payload and initial disk markers must differ")
    document = {
        "schema": 1, "target_sha256": range_hash(payload, 0, SLOT_BYTES), "sample_sha256": blocks,
    }
    if socketcan:
        document["socketcan_protocol"] = 1
    destination.write_text(json.dumps(document, indent=2) + "\n")


if __name__ == "__main__":
    write_layout(Path(sys.argv[1]), Path(sys.argv[2]), socketcan=sys.argv[3:] == ["--socketcan"])
