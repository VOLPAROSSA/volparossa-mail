#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Package Thunderbird paired mail or register its Linux native host."""

import argparse
from collections.abc import Iterable
import gzip
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
from typing import Final
import zipfile

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "extensions/volparossa-peer-draft"
HOST = ROOT / "integration/peer-mail/thunderbird-host.py"
ADDON_ID = "volparossa-peer-draft@volparossa.local"
NAME = "org.volparossa.peer_mail"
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


def register(node):
    directory = Path.home() / ".mozilla/native-messaging-hosts"
    directory.mkdir(parents=True, exist_ok=True)
    resolved = Path(node).resolve(strict=True)
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise ValueError("select an executable Node runtime with --node")
    if not os.access(HOST, os.X_OK):
        raise ValueError("the native mail host must be executable")
    target = directory / (NAME + ".json")
    manifest = {
        "name": NAME,
        "description": "Deliver a local Thunderbird draft to a paired contact",
        "path": str(HOST),
        "type": "stdio",
        "allowed_extensions": [ADDON_ID],
    }
    data = (json.dumps(manifest, indent=2) + "\n").encode()
    exists = os.path.lexists(target)
    if exists and (target.is_symlink() or not target.is_file() or target.read_bytes() != data):
        raise ValueError("a different native host is already registered at " + str(target))
    # The desktop launcher and the onboarding shell can have different PATHs.
    # Retarget only our runtime link when the owner registers a new Node build.
    runtime = directory / (NAME + ".node")
    if os.path.lexists(runtime) and not runtime.is_symlink():
        raise ValueError("a different file already occupies " + str(runtime))
    if not runtime.is_symlink() or runtime.readlink() != resolved:
        with tempfile.TemporaryDirectory(dir=directory) as staging:
            link = Path(staging) / "node"
            link.symlink_to(resolved)
            os.replace(link, runtime)
    if not exists:
        with tempfile.NamedTemporaryFile(dir=directory) as tmp:
            tmp.write(data)
            tmp.flush()
            publish_once(Path(tmp.name), target)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    if EXTENSION.is_dir():
        actions.add_parser("package").add_argument("xpi", type=Path)
        actions.add_parser("bundle").add_argument("archive", type=Path)
    registration = actions.add_parser("register")
    registration.add_argument("--node", type=Path, default=shutil.which("node"), help="Node executable used for pairing")
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "package":
        package(args.xpi)
        print(args.xpi)
    elif args.action == "bundle":
        bundle(args.archive)
        print(args.archive)
    else:
        if args.node is None:
            registration.error("provide --node or put the pairing runtime on PATH")
        print(register(args.node))
