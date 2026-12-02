# SPDX-License-Identifier: GPL-3.0-only
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import tarfile
from typing import BinaryIO
import zlib

from public_ai_peer_trial import ProofMismatch, check_peer_join, read_record

ARCHIVE = "volparossa-public-ai-linux.tar.gz"
XPI = "volparossa-public-ai.xpi"
HOST = "scripts/public_compute_host.py"
MAX_BUNDLE_BYTES = 1_048_576


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_bounded(stream: BinaryIO, limit: int) -> bytes:
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ProofMismatch("bundle data exceeds its size bound")
    return data


def bundle_members(compressed: bytes) -> tuple[bytes, bytes]:
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
        payload = read_bounded(stream, MAX_BUNDLE_BYTES)
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as archive:
        members = archive.getmembers()
        names = {member.name for member in members}
        if len(names) != len(members) or not {XPI, HOST} <= names:
            raise ProofMismatch("bundle has duplicate or missing members")
        xpi, host = (archive.getmember(name) for name in (XPI, HOST))
        if (any(not member.isfile() or member.issparse() or not 0 < member.size <= MAX_BUNDLE_BYTES
                for member in (xpi, host)) or host.mode & 0o111 != 0o111):
            raise ProofMismatch("bundle has an invalid add-on or native host member")
        xpi_file, host_file = archive.extractfile(xpi), archive.extractfile(host)
        if xpi_file is None or host_file is None:
            raise ProofMismatch("bundle members cannot be read")
        return read_bounded(xpi_file, MAX_BUNDLE_BYTES), read_bounded(host_file, MAX_BUNDLE_BYTES)


def verify(package: Path, core: Path) -> dict[str, str]:
    installed = read_record(package / "receipt.json", limit=16_384)
    required = ("passed", "installed_from_bundle", "no_unapproved_connection",
                "native_answer", "native_cancel", "profile_removed")
    if any(installed.get(field) is not True for field in required) or installed.get("real_peer_execution") is not False:
        raise ProofMismatch("installation receipt does not prove the synthetic broker scenario")

    with (package / ARCHIVE).open("rb") as stream:
        compressed = read_bounded(stream, MAX_BUNDLE_BYTES)
    archive_sha = digest(compressed)
    with (package / f"{ARCHIVE}.sha256").open("rb") as stream:
        expected = f"{archive_sha}  {ARCHIVE}\n".encode()
        if read_bounded(stream, len(expected)) != expected or installed.get("archive_sha256") != archive_sha:
            raise ProofMismatch("archive checksum and installation receipt disagree")

    xpi, host = bundle_members(compressed)
    panel, result, workers, provision = (
        read_record(core / f"agent-cooperative-mail-{record}.json")
        for record in ("panel", "result", "observation", "provision")
    )
    check_peer_join(panel, result, workers)
    xpi_sha, host_sha = digest(xpi), digest(host)
    if any(record.get("xpi_sha256") != xpi_sha for record in (installed, panel, provision)):
        raise ProofMismatch("add-on bytes differ between installation and peer execution")
    files = provision.get("files")
    if not isinstance(files, dict) or files.get(HOST) != {"bytes": len(host), "sha256": host_sha}:
        raise ProofMismatch("native host bytes differ from the live peer input")
    return {"archive_sha256": archive_sha, "xpi_sha256": xpi_sha, "native_host_sha256": host_sha}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compare a hosted Mail installation artifact with the live Core peer artifact.",
        epilog="Run the independent Core route verifier separately.",
    )
    parser.add_argument("mail_artifact", type=Path)
    parser.add_argument("core_artifact", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.mail_artifact, args.core_artifact)))
    except (OSError, ValueError, tarfile.TarError, KeyError, TypeError, EOFError, zlib.error) as error:
        parser.exit(1, f"Public AI artifact verification failed: {error}\n")


if __name__ == "__main__":
    main()
