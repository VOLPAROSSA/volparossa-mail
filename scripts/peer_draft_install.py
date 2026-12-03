#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Package Thunderbird paired mail or manage its Linux native host."""

import argparse
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
import fcntl
import gzip
import json
import os
from pathlib import Path
import shutil
import stat
import tarfile
import tempfile
from typing import Final
import zipfile

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "extensions/volparossa-peer-draft"
HOST = ROOT / "integration/peer-mail/thunderbird-host.py"
ADDON_ID = "volparossa-peer-draft@volparossa.local"
NAME = "org.volparossa.peer_mail"
MAX_MANIFEST_BYTES = 32 * 1024
MAX_BACKUP_BYTES = 192 * 1024
BUNDLE_FILES: Final = (
    "LICENSE",
    "THIRD_PARTY_LICENSES.md",
    "docs/paired-mail-linux.md",
    "extensions/volparossa-mail-host/jmap.mjs",
    "integration/peer-mail/accept.py",
    "integration/peer-mail/contacts.py",
    "integration/peer-mail/import-mime.mjs",
    "integration/peer-mail/pickup.py",
    "integration/peer-mail/send_selected.py",
    "integration/peer-mail/thunderbird-host.py",
    "integration/signal-mail/cli.mjs",
    "integration/signal-mail/deposit.py",
    "integration/signal-mail/files.mjs",
    "integration/signal-mail/package-lock.json",
    "integration/signal-mail/package.json",
    "integration/signal-mail/protocol.mjs",
    "integration/signal-mail/route.mjs",
    "scripts/peer_draft_install.py",
)


def publish_once(source: Path, destination: Path) -> bool:
    """Publish atomically, allowing another installer to finish the same file."""
    try:
        os.link(source, destination)
    except FileExistsError:
        if (destination.is_symlink() or not destination.is_file()
                or destination.stat().st_size != source.stat().st_size
                or destination.read_bytes() != source.read_bytes()):
            raise
        return False
    return True


def package_xpi(path: Path, sources: Iterable[Path]) -> None:
    # Fixed ZIP metadata keeps the same extension sources reproducible.
    with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
        with zipfile.ZipFile(tmp, "w") as archive:
            for source in (*sources, ROOT / "LICENSE"):
                entry = zipfile.ZipInfo(source.name)
                entry.external_attr = 0o100644 << 16
                archive.writestr(entry, source.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
        tmp.flush()
        publish_once(Path(tmp.name), path)


def package(path: Path) -> None:
    package_xpi(path, (EXTENSION / name for name in
                       ("manifest.json", "background.js", "draft.html", "draft.css", "draft.mjs")))


def write_bundle(path: Path, sources: dict[str, Path], executable: Path) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent) as output:
        with gzip.GzipFile(filename="", fileobj=output, mode="wb", mtime=0) as compressed, \
                tarfile.open(fileobj=compressed, mode="w") as archive:
            for name, source in sorted(sources.items()):
                info = tarfile.TarInfo(name)
                info.mode = 0o755 if source == executable else 0o644
                with source.open("rb") as payload:
                    info.size = os.fstat(payload.fileno()).st_size
                    archive.addfile(info, payload)
        output.flush()
        publish_once(Path(output.name), path)


def bundle(path: Path) -> None:
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        staging = Path(temp)
        xpi = staging / "volparossa-peer-draft.xpi"
        package(xpi)
        sources = {name: ROOT / name for name in BUNDLE_FILES}
        sources[xpi.name] = xpi
        write_bundle(path, sources, HOST)


def manifest(host: Path) -> dict[str, str | list[str]]:
    return {
        "name": NAME,
        "description": "Deliver a local Thunderbird draft to a paired contact",
        "path": str(host),
        "type": "stdio",
        "allowed_extensions": [ADDON_ID],
    }


def manifest_bytes(host: Path) -> bytes:
    data = (json.dumps(manifest(host), indent=2) + "\n").encode()
    if len(data) > MAX_MANIFEST_BYTES:
        raise ValueError("the new native host manifest exceeds its size bound")
    return data


def owner_directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError("registration and backup directories must be owned and writable only by your account")


@contextmanager
def registration_lock() -> Iterator[Path]:
    directory = Path.home() / ".mozilla/native-messaging-hosts"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = directory.resolve(strict=True)
    owner_directory(directory)
    fd = os.open(directory / (NAME + ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("the native host registration lock must be an owner-only regular file")
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield directory


def read_owner_file(path: Path, maximum: int, private: bool = False) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or not 0 < info.st_size <= maximum
                or (private and stat.S_IMODE(info.st_mode) != 0o600)):
            raise ValueError("native host records must be bounded regular files owned by your account")
        data = stream.read(maximum + 1)
        if len(data) > maximum:
            raise ValueError("native host record exceeds its size bound")
        if private:
            os.fsync(stream.fileno())
            sync_directory(path.parent)
        return data


def sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_record(path: Path, data: bytes, *, replace: bool) -> None:
    fd, temporary = tempfile.mkstemp(prefix=NAME + ".", dir=path.parent)
    staged = Path(temporary)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(staged, path)
        else:
            os.link(staged, path)
            staged.unlink()
        sync_directory(path.parent)
    finally:
        staged.unlink(missing_ok=True)


def executable(path: Path) -> Path:
    if (not path.is_absolute() or path.resolve(strict=True) != path or not path.is_file()
            or not os.access(path, os.X_OK)):
        raise ValueError("the selected native host or Node runtime must be a canonical executable file")
    return path


def node_binding(directory: Path) -> Path:
    runtime = directory / (NAME + ".node")
    if not runtime.is_symlink():
        raise ValueError("the paired native host needs its existing Node runtime link")
    return executable(runtime.readlink())


def parse_record(data: bytes):
    def unique_fields(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("native host records cannot contain duplicate fields")
        return result
    return json.loads(data, object_pairs_hook=unique_fields)


def checked_backup(path: Path, target: Path) -> tuple[bytes, bytes, Path]:
    record = parse_record(read_owner_file(path, MAX_BACKUP_BYTES, private=True))
    if (not isinstance(record, dict) or set(record) != {"version", "registration", "before", "after", "node"}
            or type(record["version"]) is not int or record["version"] != 1
            or record["registration"] != str(target)
            or not all(isinstance(record[key], str) for key in ("before", "after", "node"))):
        raise ValueError("backup belongs to a different registration or has an invalid format")
    before, after = (bytes.fromhex(record[key]) for key in ("before", "after"))
    if not all(0 < len(data) <= MAX_MANIFEST_BYTES for data in (before, after)):
        raise ValueError("backup manifest exceeds its size bound")
    for data in (before, after):
        parsed = parse_record(data)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("path"), str):
            raise ValueError("backup native host manifest is invalid")
        host = Path(parsed["path"])
        if (not host.is_absolute() or ".." in host.parts
                or host.parts[-3:] != ("integration", "peer-mail", "thunderbird-host.py")
                or parsed != manifest(host)):
            raise ValueError("backup native host manifest has a different scope")
    return before, after, Path(record["node"])


def backup_location(backup: Path, target: Path) -> Path:
    if not backup.is_absolute():
        raise ValueError("select an absolute rollback file path in an existing owner directory")
    path = backup.parent.resolve(strict=True) / backup.name
    if path == target:
        raise ValueError("the rollback file must differ from the active registration")
    owner_directory(path.parent)
    return path


def upgrade_host(from_package: Path, backup: Path) -> Path:
    if not from_package.is_absolute():
        raise ValueError("provide the absolute path of the original paired Mail package")
    old_host = executable(from_package.resolve(strict=True) / "integration/peer-mail/thunderbird-host.py")
    new_host = executable(HOST)
    if old_host == new_host:
        raise ValueError("the original and new paired Mail packages must be in separate directories")
    after = manifest_bytes(new_host)
    with registration_lock() as directory:
        target = directory / (NAME + ".json")
        backup = backup_location(backup, target)
        node = node_binding(directory)
        live = read_owner_file(target, MAX_MANIFEST_BYTES)
        if os.path.lexists(backup):
            before, recorded_after, recorded_node = checked_backup(backup, target)
            if recorded_after != after or recorded_node != node or parse_record(before) != manifest(old_host):
                raise ValueError("backup describes a different host upgrade or Node binding")
        else:
            before = live
            if parse_record(before) != manifest(old_host):
                raise ValueError("the existing native host is not from the selected old package")
            record = dict(version=1, registration=str(target), before=before.hex(), after=after.hex(), node=str(node))
            serialized = (json.dumps(record, sort_keys=True) + "\n").encode()
            if len(serialized) > MAX_BACKUP_BYTES:
                raise ValueError("the rollback record exceeds its size bound")
            write_record(backup, serialized, replace=False)
        if live not in (before, after):
            raise ValueError("the native host registration changed after the recorded upgrade")
        if live != after:
            write_record(target, after, replace=True)
        else:
            sync_directory(directory)
        return target


def restore_host(backup: Path) -> Path:
    with registration_lock() as directory:
        target = directory / (NAME + ".json")
        backup = backup_location(backup, target)
        before, after, node = checked_backup(backup, target)
        if parse_record(after) != manifest(HOST):
            raise ValueError("run restore-host from the package used for the recorded upgrade")
        executable(Path(parse_record(before)["path"]))
        if node_binding(directory) != node:
            raise ValueError("the Node runtime binding changed after the recorded upgrade")
        live = read_owner_file(target, MAX_MANIFEST_BYTES)
        if live not in (before, after):
            raise ValueError("the native host registration changed after the recorded upgrade")
        if live != before:
            write_record(target, before, replace=True)
        else:
            sync_directory(directory)
        return target


def register(node: Path) -> Path:
    resolved = executable(Path(node).resolve(strict=True))
    executable(HOST)
    data = manifest_bytes(HOST)
    with registration_lock() as directory:
        target = directory / (NAME + ".json")
        exists = os.path.lexists(target)
        if exists and read_owner_file(target, MAX_MANIFEST_BYTES) != data:
            raise ValueError("a different native host is already registered at " + str(target))
        runtime = directory / (NAME + ".node")
        if os.path.lexists(runtime) and not runtime.is_symlink():
            raise ValueError("a different file already occupies " + str(runtime))
        if not runtime.is_symlink() or runtime.readlink() != resolved:
            with tempfile.TemporaryDirectory(dir=directory) as staging:
                link = Path(staging) / "node"
                link.symlink_to(resolved)
                os.replace(link, runtime)
                sync_directory(directory)
        if not exists:
            write_record(target, data, replace=False)
        return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    if EXTENSION.is_dir():
        actions.add_parser("package").add_argument("xpi", type=Path)
        actions.add_parser("bundle").add_argument("archive", type=Path)
    registration = actions.add_parser("register")
    registration.add_argument("--node", type=Path, default=shutil.which("node"), help="Node executable used for pairing")
    upgrade = actions.add_parser("upgrade-host")
    upgrade.add_argument("--from-package", required=True, type=Path)
    upgrade.add_argument("--backup", required=True, type=Path)
    actions.add_parser("restore-host").add_argument("--backup", required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "package":
        package(args.xpi)
        print(args.xpi)
    elif args.action == "bundle":
        bundle(args.archive)
        print(args.archive)
    elif args.action in ("upgrade-host", "restore-host"):
        try:
            if args.action == "upgrade-host":
                print(upgrade_host(args.from_package, args.backup))
            else:
                print(restore_host(args.backup))
        except (OSError, ValueError) as error:
            parser.exit(1, f"Paired Mail registration refused: {error}\n")
    else:
        if args.node is None:
            registration.error("provide --node or put the pairing runtime on PATH")
        print(register(args.node))
