# SPDX-License-Identifier: GPL-3.0-only

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from urllib.parse import urlsplit

from tuf.api import exceptions
from tuf.api.metadata import Metadata, Root, TargetFile
from tuf.ngclient import Updater
from tuf.ngclient.fetcher import FetcherInterface

UPDATE_HOST = "volparossa-update.invalid"
TARGET = "volparossa-paired-mail-linux-x86_64-alpha.tar.gz"
MAX_PACKAGE_BYTES = 16 * 1024 * 1024
MAX_ROOT_BYTES = 512 * 1024
GIT_REVISION = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
FEED_PATH = re.compile(r"/(metadata|targets)/([A-Za-z0-9][A-Za-z0-9_.-]*)")


class ReleaseError(ValueError):
    pass


@contextmanager
def directory(path: Path | str, parent_fd: int | None = None) -> Iterator[int]:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    try:
        yield fd
    finally:
        os.close(fd)


class DirectoryFetcher(FetcherInterface):
    def __init__(self, feed_fd: int):
        self.feed_fd = feed_fd

    def _fetch(self, url: str) -> Iterator[bytes]:
        parsed = urlsplit(url)
        path = FEED_PATH.fullmatch(parsed.path)
        if parsed.scheme != "https" or parsed.netloc != UPDATE_HOST or parsed.query or parsed.fragment or not path:
            raise exceptions.DownloadError("unexpected update location")
        try:
            with directory(path[1], self.feed_fd) as folder:
                fd = os.open(path[2], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
                with os.fdopen(fd, "rb") as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                        raise exceptions.DownloadError("update data must be a regular file")
                    while chunk := stream.read(64 * 1024):
                        yield chunk
        except FileNotFoundError as exc:
            raise exceptions.DownloadHTTPError("update data unavailable", 404) from exc
        except OSError as exc:
            raise exceptions.DownloadError("could not read update data as a regular file") from exc


def signed_release(target: TargetFile, core_revision: str) -> dict:
    if target.path != TARGET:
        raise ReleaseError("paired Mail update unavailable")
    release = target.custom
    if not isinstance(release, dict) or set(release) != {"sequence", "source_revision", "core_revision"}:
        raise ReleaseError("invalid paired Mail release metadata")
    if (type(release["sequence"]) is not int or release["sequence"] < 1
            or not isinstance(release["source_revision"], str)
            or not GIT_REVISION.fullmatch(release["source_revision"])
            or release["core_revision"] != core_revision):
        raise ReleaseError("invalid or incompatible paired Mail release")
    sha256 = target.hashes.get("sha256", "")
    if not SHA256.fullmatch(sha256) or not 0 < target.length <= MAX_PACKAGE_BYTES:
        raise ReleaseError("invalid paired Mail package size or digest")
    return {**release, "sha256": sha256, "length": target.length}


def owner_directory(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ReleaseError("update state needs an owner-only directory")


def pin_bootstrap(state: Path, work: Path, state_fd: int, bootstrap: bytes) -> None:
    pin = state / "bootstrap.sha256"
    expected = hashlib.sha256(bootstrap).hexdigest() + "\n"
    if pin.exists():
        if pin.read_text() != expected:
            raise ReleaseError("locally enrolled update root changed")
        return
    if (state / "metadata").exists() or (state / "staged.json").exists():
        raise ReleaseError("locally enrolled update root is missing")
    initial = Metadata.from_bytes(bootstrap)
    if not isinstance(initial.signed, Root):
        raise ReleaseError("trusted bootstrap must contain TUF root metadata")
    initial.signed.verify_delegate(Root.type, initial.signed_bytes, initial.signatures)
    staged = work / pin.name
    with staged.open("w") as stream:
        stream.write(expected)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(staged, pin)
    os.fsync(state_fd)


def sync_metadata(path: Path) -> None:
    for member in path.iterdir():
        mode = member.lstat().st_mode
        if stat.S_ISDIR(mode):
            sync_metadata(member)
        elif stat.S_ISREG(mode):
            with member.open("rb") as stream:
                os.fsync(stream.fileno())
    with directory(path) as fd:
        os.fsync(fd)


def stage_update(root: Path, feed: Path, state: Path, core_revision: str, min_sequence: int) -> dict:
    if not GIT_REVISION.fullmatch(core_revision) or min_sequence < 1:
        raise ReleaseError("locally enrolled Core revision and release sequence required")
    local_feed, local_state = feed.resolve(), state.resolve()
    if (local_state.is_relative_to(local_feed) or local_feed.is_relative_to(local_state)
            or root.resolve().is_relative_to(local_feed)):
        raise ReleaseError("the feed must be separate from local trust and state")
    with root.open("rb") as stream:
        bootstrap = stream.read(MAX_ROOT_BYTES + 1)
    if not 0 < len(bootstrap) <= MAX_ROOT_BYTES:
        raise ReleaseError("invalid trusted root size")
    owner_directory(state)
    with directory(state) as state_fd, directory(feed) as feed_fd:
        fcntl.flock(state_fd, fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(dir=state) as work_dir:
            work = Path(work_dir)
            pin_bootstrap(state, work, state_fd, bootstrap)
            metadata = state / "metadata"
            owner_directory(metadata)
            updater = Updater(
                str(metadata), f"https://{UPDATE_HOST}/metadata/",
                target_base_url=f"https://{UPDATE_HOST}/targets/",
                fetcher=DirectoryFetcher(feed_fd), bootstrap=bootstrap,
            )
            try:
                target = updater.get_targetinfo(TARGET)
            finally:
                sync_metadata(metadata)
                os.fsync(state_fd)
            if target is None:
                raise ReleaseError("paired Mail update unavailable")
            release = signed_release(target, core_revision)
            if release["sequence"] < min_sequence:
                raise ReleaseError("paired Mail release is older than the local minimum")

            receipt = state / "staged.json"
            if receipt.exists():
                previous = json.loads(receipt.read_bytes())
                if (release["sequence"] < previous["sequence"]
                        or (release["sequence"] == previous["sequence"] and release != previous)):
                    raise ReleaseError("paired Mail release is older or reused a sequence")

            package = state / f'{release["sha256"]}.tar.gz'
            if updater.find_cached_target(target, str(package)) is None:
                downloaded = work / "download.tar.gz"
                updater.download_target(target, str(downloaded))
                with downloaded.open("rb") as stream:
                    os.fsync(stream.fileno())
                os.replace(downloaded, package)
                os.fsync(state_fd)

            staged = work / receipt.name
            with staged.open("w") as stream:
                json.dump(release, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(staged, receipt)
            os.fsync(state_fd)
    return release


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage a verified Linux paired Mail update.")
    parser.add_argument("--trusted-root", required=True, type=Path)
    parser.add_argument("--feed", required=True, type=Path)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--core-revision", required=True)
    parser.add_argument("--min-sequence", required=True, type=int)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        stage = stage_update(args.trusted_root, args.feed, args.state, args.core_revision, args.min_sequence)
    except (exceptions.RepositoryError, exceptions.DownloadError, OSError, ValueError, TypeError, KeyError) as exc:
        print(f"Mail update refused: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"state": "verified", **stage}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
