#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only

import argparse
import base64
from dataclasses import dataclass
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from typing import Final
from urllib.parse import urlsplit
import zipfile

HERE: Final = Path(__file__).resolve().parent
ROOT: Final = HERE.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(HERE))
from peer_draft_install import BUNDLE_FILES, HOST_MEMBER, XPI_NAME, package, update_members
from verified_archives import PackageInputError, copy_node, extract_archive, verified_archive

DEPENDENCIES: Final = (
    "volparossa, volparossa-core-apps (= 1), python3 (>= 3.11), ca-certificates, "
    "libc6 (>= 2.36), libstdc++6, libgcc-s1, libatomic1, libgtk-3-0t64, "
    "libasound2t64, libdbus-glib-1-2, libnss3, libnspr4, libx11-xcb1, "
    "libxt6, libxtst6, libgbm1, libdrm2, fonts-dejavu-core"
)
SIGNAL_MODULE: Final = "prebuilds/linux-x64/@signalapp+libsignal-client.node"
SIGNAL_SHA256: Final = "e24a9e4c701686327d602944de2fc383bccf1b93c371661dd5998f97d8aed7d4"
DEBIAN_REVISION: Final = 4


@dataclass(frozen=True, slots=True)
class PackageInputs:
    paired: Path
    thunderbird: Path
    node: Path
    npm: Path


def read_paired(path: Path) -> dict[str, bytes]:
    with path.open("rb") as source:
        raw = source.read(16 * 1024**2 + 1)
    if len(raw) > 16 * 1024**2:
        raise PackageInputError("paired_archive_oversized")
    contents = update_members(raw)
    if any(contents[name] != (ROOT / name).read_bytes() for name in BUNDLE_FILES):
        raise PackageInputError("paired_source_differs")
    with tempfile.TemporaryDirectory() as temporary:
        expected = Path(temporary) / XPI_NAME
        package(expected)
        if contents[XPI_NAME] != expected.read_bytes():
            raise PackageInputError("paired_addon_differs")
    return contents


def retain_npm_license(target: Path, package_id: str) -> None:
    if any((target / name).is_file() for name in ("LICENSE", "license", "license-mit", "license-cc0")):
        return
    provenance = HERE / "libsignal-license.json"
    record = json.loads(provenance.read_bytes())
    if package_id != record["package"] + "@" + record["version"]:
        raise PackageInputError("npm_license_missing[" + package_id + "]")
    source = (HERE / "licenses/libsignal-0.100.0-AGPL-3.0.txt").read_bytes()
    if len(source) != record["bytes"] or hashlib.sha256(source).hexdigest() != record["sha256"]:
        raise PackageInputError("npm_license_digest_differs[" + package_id + "]")
    with (target / "LICENSE").open("xb") as output:
        output.write(source)
    shutil.copyfile(provenance, target / "VOLPAROSSA-LICENSE-SOURCE.json")


def stage_npm(inputs: Path, destination: Path) -> None:
    lock = json.loads((ROOT / "integration/signal-mail/package-lock.json").read_bytes())["packages"]
    packages = {name: record for name, record in lock.items() if name}
    expected = {Path(urlsplit(record["resolved"]).path).name for record in packages.values()}
    if {entry.name for entry in inputs.iterdir()} != expected or len(expected) != 3:
        raise PackageInputError("npm_archive_inventory_differs")
    for name, record in packages.items():
        url = urlsplit(record["resolved"])
        if (url.scheme != "https" or url.netloc != "registry.npmjs.org"
                or not re.fullmatch(r"node_modules/(?:@[a-z0-9-]+/)?[a-z0-9-]+", name)
                or not record["integrity"].startswith("sha512-")):
            raise PackageInputError("npm_lock_unsupported")
        digest = base64.b64decode(record["integrity"][7:], validate=True).hex()
        target = destination / name.removeprefix("node_modules/")
        target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        with verified_archive(inputs / Path(url.path).name, ("sha512", digest), 256 * 1024**2) as source:
            extract_archive(source, target, "package")
        retain_npm_license(target, name.removeprefix("node_modules/") + "@" + record["version"])
    native = destination / "@signalapp/libsignal-client" / SIGNAL_MODULE
    if hashlib.sha256(native.read_bytes()).hexdigest() != SIGNAL_SHA256:
        raise PackageInputError("signal_native_module_differs")


def stage_payload(inputs: PackageInputs, staging: Path) -> str:
    app = staging / "usr/lib/volparossa-mail/app"
    app.mkdir(mode=0o755, parents=True)
    contents = read_paired(inputs.paired)
    for name, body in contents.items():
        target = app / name
        target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        target.write_bytes(body)
        target.chmod(0o755 if name == HOST_MEMBER else 0o644)
    for name in ("mail_core_setup.py", "mail_core_socket.py", "mail_first_launch.py", "mail_managed_install.py"):
        shutil.copyfile(ROOT / "scripts" / name, app / "scripts" / name)
    runtime = staging / "usr/lib/volparossa-mail/runtime"
    runtime.mkdir(mode=0o755)
    thunderbird = json.loads((ROOT / "third_party/thunderbird-extension-smoke.json").read_bytes())["runtime_inputs"]
    with verified_archive(inputs.thunderbird, ("sha512", thunderbird["distribution_sha512"]),
                          thunderbird["distribution_bytes"]) as source:
        extract_archive(source, runtime / "thunderbird", "thunderbird")
    if hashlib.sha256((runtime / "thunderbird/thunderbird").read_bytes()).hexdigest() != thunderbird["launcher_sha256"]:
        raise PackageInputError("thunderbird_launcher_differs")
    node = json.loads((HERE / "node-linux-x64.json").read_bytes())
    with verified_archive(inputs.node, ("sha256", node["sha256"]), node["bytes"]) as source:
        copy_node(source, runtime / "node")
    stage_npm(inputs.npm, app / "integration/signal-mail/node_modules")
    launcher = staging / "usr/bin/volparossa-mail"
    launcher.parent.mkdir(mode=0o755, parents=True)
    shutil.copyfile(HERE / "volparossa-mail", launcher)
    launcher.chmod(0o755)
    desktop = staging / "usr/share/applications/org.volparossa.Mail.desktop"
    desktop.parent.mkdir(mode=0o755, parents=True)
    shutil.copyfile(HERE / desktop.name, desktop)
    notices = staging / "usr/share/doc/volparossa-mail"
    notices.mkdir(mode=0o755, parents=True)
    for name in ("LICENSE", "THIRD_PARTY_LICENSES.md"):
        shutil.copyfile(ROOT / name, notices / name)
    shutil.copyfile(ROOT / "third_party/MPL-2.0.txt", notices / "Thunderbird-MPL-2.0.txt")
    shutil.copyfile(runtime / "node/LICENSE", notices / "Node-LICENSE.txt")
    for name in ("node-linux-x64.json", "libsignal-license.json", "README.md", "copyright"):
        shutil.copyfile(HERE / name, notices / name)
    with zipfile.ZipFile(io.BytesIO(contents[XPI_NAME])) as addon:
        version = json.loads(addon.read("manifest.json"))["version"]
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", version) is None:
        raise PackageInputError("addon_version_unsupported")
    return f"{version}-{DEBIAN_REVISION}"


def build(inputs: PackageInputs, output: Path, epoch: int) -> None:
    if (os.geteuid() == 0 or os.uname().machine != "x86_64"
            or tuple(os.environ.get(key) for key in ("GITHUB_ACTIONS", "RUNNER_ENVIRONMENT", "RUNNER_OS"))
            != ("true", "github-hosted", "Linux")):
        raise PackageInputError("build_requires_unprivileged_hosted_linux")
    if not output.is_absolute() or output.parent.resolve(strict=True) != output.parent or os.path.lexists(output):
        raise PackageInputError("output_must_be_new_canonical_path")
    with tempfile.TemporaryDirectory(prefix="mail-deb-", dir=output.parent) as temporary:
        staging = Path(temporary) / "package"
        staging.mkdir(mode=0o755)
        version = stage_payload(inputs, staging)
        metadata = staging / "DEBIAN"
        metadata.mkdir(mode=0o755)
        size = sum(path.stat().st_size for path in staging.rglob("*") if path.is_file())
        (metadata / "control").write_text(
            "Package: volparossa-mail\nVersion: " + version + "\nArchitecture: amd64\n"
            "Section: mail\nPriority: optional\nMaintainer: VOLPAROSSA contributors\n"
            "Installed-Size: " + str((size + 1023) // 1024) + "\nDepends: " + DEPENDENCIES + "\n"
            "Description: VOLPAROSSA Mail development candidate with private Thunderbird runtime\n")
        for path in [*staging.rglob("*"), staging]:
            path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o111 else 0o644)
            os.utime(path, (epoch, epoch), follow_symlinks=False)
        candidate = Path(temporary) / "volparossa-mail.deb"
        subprocess.run(["/usr/bin/dpkg-deb", "--root-owner-group", "--build", "--uniform-compression",
                        "-Zxz", str(staging), str(candidate)], check=True, timeout=300,
                       env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "SOURCE_DATE_EPOCH": str(epoch)})
        os.link(candidate, output)


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage a verified Mail Debian candidate on a disposable hosted runner")
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--paired-bundle", type=Path)
    parser.add_argument("--thunderbird-archive", type=Path)
    parser.add_argument("--node-archive", type=Path)
    parser.add_argument("--npm-archives", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--source-date-epoch", type=int)
    args = parser.parse_args()
    if not args.build:
        print(json.dumps({"mode": "preview", "package": "volparossa-mail", "architecture": "amd64",
                          "depends": DEPENDENCIES, "debian_revision": DEBIAN_REVISION,
                          "explicit_profile_required": False, "maintainer_scripts": False}))
        return 0
    required = (args.paired_bundle, args.thunderbird_archive, args.node_archive, args.npm_archives, args.output)
    if any(value is None for value in required) or args.source_date_epoch is None or args.source_date_epoch < 0:
        parser.error("build requires all four input paths, a new output and a nonnegative source date epoch")
    try:
        build(PackageInputs(args.paired_bundle, args.thunderbird_archive, args.node_archive, args.npm_archives),
              args.output, args.source_date_epoch)
    except (OSError, ValueError, tarfile.TarError, subprocess.SubprocessError) as error:
        parser.exit(1, "Mail package build refused: " + str(error) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
