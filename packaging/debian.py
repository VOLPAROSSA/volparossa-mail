# SPDX-License-Identifier: GPL-3.0-only

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Iterator

from verified_archives import PackageInputError


@contextmanager
def debian_staging(output: Path) -> Iterator[Path]:
    if (os.geteuid() == 0 or os.uname().machine != "x86_64"
            or tuple(os.environ.get(key) for key in ("GITHUB_ACTIONS", "RUNNER_ENVIRONMENT", "RUNNER_OS"))
            != ("true", "github-hosted", "Linux")):
        raise PackageInputError("build_requires_unprivileged_hosted_linux")
    if not output.is_absolute() or output.parent.resolve(strict=True) != output.parent or os.path.lexists(output):
        raise PackageInputError("output_must_be_new_canonical_path")
    with tempfile.TemporaryDirectory(prefix="mail-deb-", dir=output.parent) as temporary:
        staging = Path(temporary) / "package"
        staging.mkdir(mode=0o755)
        yield staging


def write_control(staging: Path, name: str, version: str, dependencies: str, description: str) -> Path:
    metadata = staging / "DEBIAN"
    metadata.mkdir(mode=0o755)
    size = sum(path.stat().st_size for path in staging.rglob("*") if path.is_file())
    (metadata / "control").write_text(
        f"Package: {name}\nVersion: {version}\nArchitecture: amd64\n"
        "Section: mail\nPriority: optional\nMaintainer: VOLPAROSSA contributors\n"
        f"Installed-Size: {(size + 1023) // 1024}\nDepends: {dependencies}\n"
        f"Description: {description}\n")
    return metadata


def publish_debian(staging: Path, output: Path, epoch: int) -> None:
    for path in [*staging.rglob("*"), staging]:
        path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o111 else 0o644)
        os.utime(path, (epoch, epoch), follow_symlinks=False)
    candidate = staging.parent / "candidate.deb"
    subprocess.run(["/usr/bin/dpkg-deb", "--root-owner-group", "--build", "--uniform-compression",
                    "-Zxz", str(staging), str(candidate)], check=True, timeout=300,
                   env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "SOURCE_DATE_EPOCH": str(epoch)})
    os.link(candidate, output)
