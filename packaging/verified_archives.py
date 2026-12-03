# SPDX-License-Identifier: GPL-3.0-only

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import tarfile
from typing import BinaryIO, Iterator


class PackageInputError(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@contextmanager
def verified_archive(path: Path, identity: tuple[str, str], limit: int) -> Iterator[BinaryIO]:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= limit:
            raise PackageInputError("archive_file_unsafe")
        algorithm, expected = identity
        if hashlib.file_digest(source, algorithm).hexdigest() != expected:
            raise PackageInputError("archive_digest_differs")
        source.seek(0)
        yield source
        after = os.fstat(source.fileno())
        if (after.st_size, after.st_mtime_ns, after.st_ctime_ns, after.st_nlink) != (
                info.st_size, info.st_mtime_ns, info.st_ctime_ns, 1):
            raise PackageInputError("archive_changed")


def extract_archive(source: BinaryIO, destination: Path, prefix: str | None = None) -> None:
    destination.mkdir(mode=0o755)
    count, expanded = 0, 0
    seen: set[Path] = set()
    with tarfile.open(fileobj=source, mode="r:*") as archive:
        for member in archive:
            count += 1
            expanded += member.size
            name = PurePosixPath(member.name)
            if (count > 30000 or expanded > 1024**3 or member.size < 0
                    or not name.parts or (prefix is not None and name.parts[0] != prefix) or name.is_absolute()
                    or any(part in (".", "..") for part in name.parts)
                    or member.linkname or member.pax_headers.get("path", member.name) != member.name
                    or not (member.isdir() or member.isfile())):
                raise PackageInputError("archive_member_unsafe")
            relative = Path(*name.parts) if prefix is None else Path(*name.parts[1:])
            if relative in seen:
                raise PackageInputError("archive_member_duplicate")
            seen.add(relative)
            target = destination / relative
            if member.isdir():
                target.mkdir(mode=0o755, parents=True, exist_ok=True)
            else:
                target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
                with archive.extractfile(member) as payload, target.open("xb") as output:
                    shutil.copyfileobj(payload, output, length=1024 * 1024)
                target.chmod(0o755 if member.mode & 0o111 else 0o644)


def copy_node(source: BinaryIO, destination: Path) -> None:
    required = {"node-v24.19.0-linux-x64/bin/node": destination / "bin/node",
                "node-v24.19.0-linux-x64/LICENSE": destination / "LICENSE"}
    with tarfile.open(fileobj=source, mode="r:xz") as archive:
        for member in archive:
            if member.name in required:
                target = required.pop(member.name)
                if not member.isfile() or not 0 < member.size <= 256 * 1024**2:
                    raise PackageInputError("node_member_unsafe")
                target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
                with archive.extractfile(member) as payload, target.open("xb") as output:
                    shutil.copyfileobj(payload, output, length=1024 * 1024)
                target.chmod(0o755 if target.name == "node" else 0o644)
    if required:
        raise PackageInputError("node_runtime_incomplete")
