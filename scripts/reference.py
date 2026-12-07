"""Install verified reference disks, firmware and pre-signed bundles."""

from hashlib import sha256
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

from qemu_guest import ROOT

REFERENCE = ROOT / ".work/reference"
RELEASE = "v0.4.0"
ARCHIVE = "reference-arm64.tar.gz"
ASSETS = "https://github.com/atharvj/firmware-update-tester/releases/download"
IMAGES = {"factory.img", "u-boot.bin", "FUT_UPDATES.ext4"}
LAYOUT = {"signature": IMAGES, "update": IMAGES | {"slot-evidence.json"}}
MAX_SIZES = {"factory.img": 256 << 20, "FUT_UPDATES.ext4": 128 << 20, "u-boot.bin": 16 << 20,
             "slot-evidence.json": 256 << 10, "SHA256SUMS": 4096}


def digest(path):
    result = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            result.update(chunk)
    return result.hexdigest()


def verify_reference(root):
    for group, names in LAYOUT.items():
        folder = root / group
        manifest = folder / "SHA256SUMS"
        if not manifest.is_file() or manifest.stat().st_size > MAX_SIZES[manifest.name]:
            raise ValueError(f"Missing or oversized checksum manifest in {folder}")
        checksums = {}
        for line in manifest.read_text().splitlines():
            match = re.fullmatch(r"([0-9a-f]{64}) [ *]([\w.-]+)", line)
            if not match or match[2] not in names or match[2] in checksums:
                raise ValueError(f"Unexpected checksum entry in {manifest}")
            checksums[match[2]] = match[1]
        if checksums.keys() != names:
            raise ValueError(f"Incomplete checksum manifest in {folder}")
        for name, expected in checksums.items():
            image = folder / name
            if (not image.is_file() or not 0 < image.stat().st_size <= MAX_SIZES[name]
                    or digest(image) != expected):
                raise ValueError(f"Missing, oversized or damaged reference file: {image}")


def extract_reference(archive, expected_sha, destination):
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha.lower()) or digest(archive) != expected_sha.lower():
        raise ValueError(f"Archive SHA-256 does not match: {archive}")
    seen = set()
    for group in LAYOUT:
        (destination / group).mkdir()
    try:
        with tarfile.open(archive, "r|gz") as source:
            for member in source:
                if member.isdir() and member.name in LAYOUT:
                    continue
                group, separator, name = member.name.partition("/")
                if (not separator or group not in LAYOUT or name not in (LAYOUT[group] | {"SHA256SUMS"})
                        or not member.isfile() or not 0 < member.size <= MAX_SIZES[name] or member.name in seen):
                    raise ValueError(f"Unexpected archive entry: {member.name!r}")
                seen.add(member.name)
                with source.extractfile(member) as data, (destination / group / name).open("xb") as target:
                    for chunk in iter(lambda: data.read(1 << 20), b""):
                        if chunk.strip(b"\0"):
                            target.write(chunk)
                        else:
                            target.seek(len(chunk), 1)
                    target.truncate()
    except tarfile.TarError as error:
        raise ValueError(f"Cannot read the reference archive: {error}") from error


def download(url, destination, limit):
    try:
        subprocess.run(["curl", "--fail", "--location", "--proto", "=https", "--proto-redir", "=https",
                        "--retry", "2", "--connect-timeout", "15", "--max-time", "600", "--max-filesize",
                        str(limit), "--output", destination, url], check=True)
    except FileNotFoundError as error:
        raise ValueError("Install curl or import a verified archive using --archive and --sha256.") from error
    except subprocess.CalledProcessError as error:
        raise ValueError(f"Cannot download {url}. Retry or use `firmware-test prepare --build`.") from error


def prepare(args):
    if bool(args.archive) != bool(args.sha256):
        raise ValueError("Use --archive FILE and --sha256 DIGEST together.")
    destination = args.output.resolve()
    if destination.exists():
        if args.build or args.archive or args.release:
            raise ValueError(f"Reference already exists: {destination}. Choose a new directory with --output.")
        verify_reference(destination)
        print(f"Using verified reference files in {destination}")
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".reference-", dir=destination.parent) as directory:
        staging = Path(directory) / "reference"
        staging.mkdir()
        if args.build:
            result = subprocess.run([ROOT / "scripts/prepare-reference.sh", staging])
            if result.returncode:
                raise ValueError("Reference build failed; see the builder output above.")
        else:
            if args.archive:
                archive, expected = args.archive, args.sha256
            else:
                version = args.release or RELEASE
                if not re.fullmatch(r"v\d+\.\d+\.\d+(?:-rc\.\d+)?", version):
                    raise ValueError("Use a release tag such as v0.2.0 or v0.2.0-rc.1.")
                archive = Path(directory) / ARCHIVE
                checksum = Path(directory) / "reference-arm64.sha256"
                url = f"{ASSETS}/{version}"
                print(f"Downloading reference ARM64 fixtures for {version}", flush=True)
                download(f"{url}/{checksum.name}", checksum, 1024)
                manifest = re.fullmatch(r"([0-9a-f]{64}) [ *]reference-arm64\.tar\.gz\n?", checksum.read_text())
                if not manifest:
                    raise ValueError("Release checksum must name reference-arm64.tar.gz.")
                expected = manifest[1]
                download(f"{url}/{ARCHIVE}", archive, 512 << 20)
            extract_reference(archive, expected, staging)
        verify_reference(staging)
        staging.rename(destination)
    print(f"Prepared verified reference files in {destination}")
