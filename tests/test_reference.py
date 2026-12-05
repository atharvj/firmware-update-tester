import io
from pathlib import PurePosixPath
import tarfile

import pytest

from reference import LAYOUT, digest, extract_reference, verify_reference


def test_import_preserves_verified_files(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    archive = tmp_path / "reference.tar.gz"
    with tarfile.open(archive, "w:gz") as bundle:
        for group, names in LAYOUT.items():
            folder = source / group
            folder.mkdir()
            checksums = []
            for name in sorted(names):
                image = folder / name
                image.write_bytes(b"content\0" + (bytes(1024 * 1024) if name == "factory.img" else b""))
                checksums.append(f"{digest(image)}  {name}\n")
            (folder / "SHA256SUMS").write_text("".join(checksums))
            bundle.add(folder, arcname=group)

    restored = tmp_path / "restored"
    restored.mkdir()
    extract_reference(archive, digest(archive), restored)
    verify_reference(restored)
    assert (restored / "update/factory.img").read_bytes() == (source / "update/factory.img").read_bytes()
    (restored / "update/factory.img").write_bytes(b"wrong image")
    with pytest.raises(ValueError, match="damaged reference file"):
        verify_reference(restored)


@pytest.mark.parametrize("name,linked", [("../bad", False), ("update/factory.img", True),
                                         ("update/signing.key", False)])
def test_import_rejects_unexpected_paths_and_links(tmp_path, name, linked):
    archive = tmp_path / "bad.tar.gz"
    with tarfile.open(archive, "w:gz") as bundle:
        member = tarfile.TarInfo(name)
        if linked:
            member.type = tarfile.SYMTYPE
            member.linkname = "../../bad"
            bundle.addfile(member)
        else:
            member.size = 1
            bundle.addfile(member, io.BytesIO(b"x"))
    destination = tmp_path / "reference"
    destination.mkdir()
    with pytest.raises(ValueError, match="Unexpected archive entry"):
        extract_reference(archive, digest(archive), destination)
    assert not (destination / PurePosixPath(name)).exists()
    assert not (tmp_path / "bad").exists()


def test_import_checks_outer_digest_before_extraction(tmp_path):
    archive = tmp_path / "bad.tar.gz"
    archive.write_bytes(b"invalid")
    destination = tmp_path / "reference"
    destination.mkdir()
    with pytest.raises(ValueError, match="SHA-256 does not match"):
        extract_reference(archive, "0" * 64, destination)
    assert not list(destination.iterdir())
