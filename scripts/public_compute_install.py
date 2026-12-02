#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only

import argparse
import fcntl
import json
import os
from pathlib import Path
import tempfile

from peer_draft_install import ROOT, package_xpi, publish_once, write_bundle

NAME = "org.volparossa.public_compute"
ADDON_ID = "volparossa-public-ai@volparossa.local"
HOST = ROOT / "scripts/public_compute_host.py"
EXTENSION = ROOT / "extensions/volparossa-public-ai"
BUNDLE_FILES = ("LICENSE", "docs/public-ai-linux.md", "scripts/peer_draft_install.py",
                "scripts/public_compute_install.py", "scripts/public_compute_host.py")


def package(path: Path) -> None:
    sources = [EXTENSION / name for name in ("manifest.json", "background.js", "index.html",
                                             "panel.mjs", "native-channel.mjs")]
    sources.extend(ROOT / "integration" / name for name in ("VolparossaCooperativeCompute.sys.mjs",
                    "VolparossaCooperativePanel.sys.mjs", "GeckoComputeChannel.sys.mjs", "mail-ai.css"))
    package_xpi(path, sources)


def bundle(path: Path) -> None:
    with tempfile.TemporaryDirectory(dir=path.parent) as temporary:
        xpi = Path(temporary) / "volparossa-public-ai.xpi"
        package(xpi)
        sources = {name: ROOT / name for name in BUNDLE_FILES}
        sources[xpi.name] = xpi
        write_bundle(path, sources, HOST)


def write_once(path: Path, data: bytes) -> bool:
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent) as staged:
        staged.write(data)
        staged.flush()
        return publish_once(Path(staged.name), path)


def register(socket: Path) -> Path:
    encoded = os.fsencode(socket)
    if not socket.is_absolute() or len(encoded) > 107 or any(c in encoded for c in (b"\r", b"\n", b"\0")):
        raise argparse.ArgumentTypeError("select an absolute Core public-task Unix socket of at most 107 bytes")
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "volparossa/mail"
    target = Path.home() / ".mozilla/native-messaging-hosts" / (NAME + ".json")
    manifest = {"name": NAME, "description": "Connect to the VOLPAROSSA public-task service",
                "path": str(HOST), "type": "stdio", "allowed_extensions": [ADDON_ID]}
    if not os.access(HOST, os.X_OK):
        raise OSError("the public compute native host must be executable")
    data = (json.dumps(manifest, indent=2) + "\n").encode()
    setting = config / "public-compute-socket"
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        if os.path.lexists(target) and (target.is_symlink() or not target.is_file()
                or target.stat().st_size != len(data) or target.read_bytes() != data):
            raise FileExistsError("a different native host is already registered at " + str(target))
        created = write_once(setting, encoded + b"\n")
        try:
            write_once(target, data)
        except BaseException:
            if created:
                setting.unlink(missing_ok=True)
            raise
    finally:
        os.close(directory)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description="Package the Thunderbird public AI add-on or register its Linux host")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("package").add_argument("xpi", type=Path)
    actions.add_parser("bundle").add_argument("archive", type=Path)
    actions.add_parser("register").add_argument("--socket", required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.action == "package":
            package(args.xpi)
            print(args.xpi)
        elif args.action == "bundle":
            bundle(args.archive)
            print(args.archive)
        else:
            print(register(args.socket))
    except (OSError, argparse.ArgumentTypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
