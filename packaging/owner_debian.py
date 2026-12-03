#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile

from debian import debian_staging, publish_debian, write_control
from verified_archives import PackageInputError, extract_archive, verified_archive

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
NAME = "volparossa-mail-owner"
VERSION = "0.16.24-1"
DEPENDENCIES = ("volparossa, volparossa-core-apps (= 1), systemd, python3 (>= 3.11), "
                "libc6 (>= 2.39), libgcc-s1, ca-certificates")
SERVER_SHA256 = "7aae97b8d5c43d2d44502bf519b53bd444b6b758cf7056ab95411e12ffc4f3ef"
SOURCE_REVISION = "af37a234981722493b74623a983581691d2b70b6"
LEGACY_LIBRARY = "/usr/local/libexec/volparossa-mail"
LIBRARY = f"/usr/lib/{NAME}"


def stage_payload(archive: Path, staging: Path) -> None:
    pin = json.loads((HERE / "stalwart-owner-pin.json").read_bytes())[0]
    member = pin["files"]["mail-custody-runtime.tar.gz"]
    runtime = staging.parent / "runtime"
    with verified_archive(archive, ("sha256", member["sha256"]), member["bytes"]) as source:
        extract_archive(source, runtime)
    if archive.stat().st_size != member["bytes"]:
        raise PackageInputError("owner_runtime_size_differs")

    manifest_path = runtime / "runtime.json"
    manifest = json.loads(manifest_path.read_bytes())
    if manifest["mail_revision"] != pin["revision"]:
        raise PackageInputError("owner_runtime_revision_differs")
    provenance = runtime / "provenance"
    build = json.loads((provenance / "stalwart-build.json").read_bytes())
    if (build["source_revision"] != SOURCE_REVISION or build["features"] != ["sqlite"]
            or build["default_features"] is not False):
        raise PackageInputError("owner_stalwart_build_differs")
    stalwart = runtime / "bin/stalwart"
    with stalwart.open("rb") as binary:
        if hashlib.file_digest(binary, "sha256").hexdigest() != SERVER_SHA256:
            raise PackageInputError("owner_stalwart_binary_differs")

    systemd = HERE / "systemd"
    library = staging / LIBRARY.lstrip("/")
    library.mkdir(parents=True)
    stalwart.replace(library / "stalwart")
    (library / "stalwart").chmod(0o755)
    for name in ("initialize-owner.py", "store.json"):
        shutil.copyfile(systemd / name, library / name)

    command = staging / "usr/bin" / NAME
    command.parent.mkdir()
    shutil.copyfile(systemd / NAME, command)
    command.chmod(0o755)
    unit_dir = staging / "usr/lib/systemd/system"
    drop_in = unit_dir / "volparossa-mail.service.d"
    drop_in.mkdir(parents=True)
    unit = (systemd / "volparossa-mail.service").read_text()
    (unit_dir / "volparossa-mail.service").write_text(unit.replace(LEGACY_LIBRARY, LIBRARY))
    shutil.copyfile(systemd / "local-jmap.conf", drop_in / "local-jmap.conf")
    sysusers = staging / "usr/lib/sysusers.d"
    sysusers.mkdir()
    shutil.copyfile(systemd / "volparossa-mail.conf", sysusers / "volparossa-mail.conf")

    docs = staging / "usr/share/doc" / NAME
    docs.mkdir(parents=True)
    shutil.copyfile(ROOT / "LICENSE", docs / "LICENSE")
    shutil.copyfile(HERE / "owner-copyright", docs / "copyright")
    notices = runtime / "notices"
    for name in ("stalwart", "cargo"):
        (notices / name).rename(docs / name)
    shutil.copyfile(notices / "cargo-index.json", docs / "cargo-index.json")
    for name in ("Cargo.lock", "stalwart-build.json", "stalwart-source.json", "stalwart-rust-toolchain.json"):
        shutil.copyfile(provenance / name, docs / name)
    shutil.copyfile(manifest_path, docs / "source-runtime.json")
    shutil.copyfile(HERE / "stalwart-owner-pin.json", docs / "source-artifact.json")

    metadata = write_control(staging, NAME, VERSION, DEPENDENCIES, "VOLPAROSSA local owner mailbox with Stalwart Community")
    for action in ("postinst", "prerm"):
        script = metadata / action
        shutil.copyfile(systemd / f"owner-{action}", script)
        script.chmod(0o755)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the dormant VOLPAROSSA owner mailbox Debian package")
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--source-date-epoch", required=True, type=int)
    args = parser.parse_args()
    if args.source_date_epoch < 0:
        parser.error("source date epoch must be nonnegative")
    try:
        with debian_staging(args.output) as staging:
            stage_payload(args.runtime, staging)
            publish_debian(staging, args.output, args.source_date_epoch)
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Owner mailbox package build refused: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
