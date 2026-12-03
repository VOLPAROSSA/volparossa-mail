# SPDX-License-Identifier: GPL-3.0-only

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import stat
import struct
import subprocess
import sys
import tempfile
from typing import BinaryIO
from urllib.parse import urlsplit
import zipfile

from tuf.api import exceptions
from tuf.api.metadata import Metadata, Root, TargetFile
from tuf.ngclient import Updater
from tuf.ngclient.fetcher import FetcherInterface

UPDATE_HOST = "volparossa-update.invalid"
TARGET = "volparossa-paired-mail-linux-x86_64-alpha.tar.gz"
PEER_FEED_NAME = "volparossa-mail-linux-x86_64-alpha-update"
PEER_FEED_TYPE = "application/vnd.volparossa.mail-tuf+zip"
MAX_PACKAGE_BYTES = 16 * 1024 * 1024
MAX_FEED_BYTES = MAX_PACKAGE_BYTES + 2 * 1024 * 1024
MAX_FEED_FILES = 512
MAX_FEED_DIRECTORY_BYTES = 128 * 1024
ZIP_END = struct.Struct("<4s4H2IH")
ZIP64_LOCATOR_BYTES = 20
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


def feed_path(url: str) -> tuple[str, str]:
    parsed = urlsplit(url)
    path = FEED_PATH.fullmatch(parsed.path)
    if parsed.scheme != "https" or parsed.netloc != UPDATE_HOST or parsed.query or parsed.fragment or not path:
        raise exceptions.DownloadError("unexpected update location")
    return path[1], path[2]


class DirectoryFetcher(FetcherInterface):
    def __init__(self, feed_fd: int):
        self.feed_fd = feed_fd

    def _fetch(self, url: str) -> Iterator[bytes]:
        kind, filename = feed_path(url)
        try:
            with directory(kind, self.feed_fd) as folder:
                fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
                with os.fdopen(fd, "rb") as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                        raise exceptions.DownloadError("update data must be a regular file")
                    while chunk := stream.read(64 * 1024):
                        yield chunk
        except FileNotFoundError as exc:
            raise exceptions.DownloadHTTPError("update data unavailable", 404) from exc
        except OSError as exc:
            raise exceptions.DownloadError("could not read update data as a regular file") from exc


class ArchiveFetcher(FetcherInterface):
    def __init__(self, feed: zipfile.ZipFile, expected_files: int):
        self.feed = feed
        members = feed.infolist()
        names = {member.orig_filename for member in members}
        if (len(members) != expected_files or len(names) != len(members)
                or sum(member.file_size for member in members) > MAX_FEED_BYTES):
            raise ReleaseError("invalid Mail update feed archive size or member count")
        if any(not FEED_PATH.fullmatch("/" + member.orig_filename)
               or member.compress_type != zipfile.ZIP_STORED
               or member.compress_size != member.file_size or member.flag_bits & 1
               or stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG)
               for member in members):
            raise ReleaseError("invalid Mail update feed archive member")

    def _fetch(self, url: str) -> Iterator[bytes]:
        kind, filename = feed_path(url)
        try:
            with self.feed.open(f"{kind}/{filename}") as stream:
                while chunk := stream.read(64 * 1024):
                    yield chunk
        except KeyError as exc:
            raise exceptions.DownloadHTTPError("update data unavailable", 404) from exc
        except (OSError, zipfile.BadZipFile) as exc:
            raise exceptions.DownloadError("could not read update data from the feed archive") from exc


def bound_feed_directory(stream: BinaryIO, length: int) -> int:
    tail_size = ZIP_END.size + ZIP64_LOCATOR_BYTES
    if length < tail_size:
        raise ReleaseError("invalid Mail update feed ZIP directory")
    stream.seek(-tail_size, os.SEEK_END)
    tail = stream.read(tail_size)
    if len(tail) != tail_size:
        raise ReleaseError("incomplete Mail update feed ZIP directory")
    signature, disk, directory_disk, disk_files, files, size, offset, comment = ZIP_END.unpack_from(
        tail, ZIP64_LOCATOR_BYTES,
    )
    if (signature != b"PK\x05\x06" or tail.startswith(b"PK\x06\x07") or disk or directory_disk or comment
            or not 0 < disk_files == files <= MAX_FEED_FILES
            or not 46 * files <= size <= MAX_FEED_DIRECTORY_BYTES or offset + size != length - ZIP_END.size):
        raise ReleaseError("invalid Mail update feed ZIP directory")
    stream.seek(0)
    return files


@dataclass(frozen=True)
class PeerFeed:
    core: Path
    control: Path
    cache: Path | None
    publisher: str
    min_revision: int
    reuse_cache: bool = False

    def __post_init__(self):
        if (not self.core.is_absolute() or not self.control.is_absolute()
                or (self.cache is not None and not self.cache.is_absolute())
                or (self.cache is None and self.reuse_cache)
                or not SHA256.fullmatch(self.publisher) or not 1 <= self.min_revision <= 2**64 - 1):
            raise ReleaseError("invalid local Core paths, feed publisher or revision")

    def fetch(self, output: Path) -> dict:
        cache_args = ["--ephemeral-cache"] if self.cache is None else ["--cache", self.cache]
        command = [
            self.core, "--control-socket", self.control, "content", "fetch-name",
            "--publisher-key", self.publisher, "--name", PEER_FEED_NAME,
            "--min-revision", str(self.min_revision), *cache_args,
            "--expected-content-type", PEER_FEED_TYPE, "--max-object-bytes", str(MAX_FEED_BYTES),
            "--quota-bytes", str(MAX_FEED_BYTES), "--local-output", output,
        ]
        if self.reuse_cache:
            command.append("--reuse-cache")
        try:
            result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=620)
        except subprocess.SubprocessError as exc:
            raise ReleaseError("Core did not retrieve the paired Mail update feed") from exc
        report = json.loads(result.stdout)
        if (not isinstance(report, dict) or report.get("operation") != "named_content_download"
                or report.get("publisher_key") != self.publisher or report.get("name") != PEER_FEED_NAME
                or report.get("local_delivery") is not True or report.get("local_output") != str(output)
                or report.get("origin_authenticated") is not False or report.get("origin_body_bytes") != 0
                or type(report.get("revision")) is not int or report["revision"] < self.min_revision):
            raise ReleaseError("Core returned a different Mail update feed")
        if self.cache is None:
            length = report.get("bytes")
            counters = (report.get("origin_body_bytes"), report.get("origin_range_requests"), report.get("peer_bytes"))
            providers = report.get("provider_peer_ids")
            if (report.get("cache_only") is not False or type(length) is not int or not 0 < length <= MAX_FEED_BYTES
                    or any(type(value) is not int for value in counters) or counters != (0, 0, length)
                    or not isinstance(providers, list) or not 1 <= len(providers) <= 16
                    or any(not isinstance(peer, str) or not 1 <= len(peer) <= 64 for peer in providers)):
                raise ReleaseError("Core did not receive the ephemeral Mail feed entirely from peers")
        return report


@contextmanager
def update_feed(source: Path | PeerFeed, work: Path) -> Iterator[FetcherInterface]:
    if isinstance(source, Path):
        with directory(source) as feed_fd:
            yield DirectoryFetcher(feed_fd)
        return
    received = work / "feed.zip"
    report = source.fetch(received)
    fd = os.open(received, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= MAX_FEED_BYTES
                or report.get("bytes") != info.st_size
                or report.get("sha256") != hashlib.file_digest(stream, "sha256").hexdigest()):
            raise ReleaseError("downloaded Mail update feed differs from Core's verified receipt")
        files = bound_feed_directory(stream, info.st_size)
        with zipfile.ZipFile(stream) as archive:
            yield ArchiveFetcher(archive, files)


def signed_release(target: TargetFile, core_revision: str) -> dict:
    if target.path != TARGET:
        raise ReleaseError("paired Mail update unavailable")
    release = target.custom
    required = {"sequence", "source_revision", "core_revision"}
    optional = {"managed_protocol", "recovery_for", "rollout_percent"}
    if not isinstance(release, dict) or not required <= release.keys() <= required | optional:
        raise ReleaseError("invalid paired Mail release metadata")
    if (type(release["sequence"]) is not int or release["sequence"] < 1
            or not isinstance(release["source_revision"], str)
            or not GIT_REVISION.fullmatch(release["source_revision"])
            or release["core_revision"] != core_revision):
        raise ReleaseError("invalid or incompatible paired Mail release")
    if "managed_protocol" in release and (
        type(release["managed_protocol"]) is not int or release["managed_protocol"] != 1
    ):
        raise ReleaseError("unsupported managed Mail release protocol")
    sha256 = target.hashes.get("sha256", "")
    if not SHA256.fullmatch(sha256) or not 0 < target.length <= MAX_PACKAGE_BYTES:
        raise ReleaseError("invalid paired Mail package size or digest")
    if "recovery_for" in release:
        failed = release["recovery_for"]
        if (release.get("managed_protocol") != 1 or not isinstance(failed, str)
                or not SHA256.fullmatch(failed) or failed == sha256):
            raise ReleaseError("invalid managed Mail recovery authority")
    if "rollout_percent" in release:
        percent = release["rollout_percent"]
        if release.get("managed_protocol") != 1 or type(percent) is not int or not 0 <= percent <= 100:
            raise ReleaseError("invalid managed Mail rollout policy")
    return {**release, "sha256": sha256, "length": target.length}


def owner_directory(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ReleaseError("update state needs an owner-only directory")


def read_bootstrap(root: Path, *, scheduled: bool) -> bytes:
    if not scheduled:
        with root.open("rb") as stream:
            return stream.read(MAX_ROOT_BYTES + 1)
    fd = os.open(root, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid())
                or info.st_nlink != 1 or info.st_mode & 0o022 or not 0 < info.st_size <= MAX_ROOT_BYTES):
            raise ReleaseError("scheduled selection requires an owner-controlled trusted root")
        bootstrap = stream.read(MAX_ROOT_BYTES + 1)
        if len(bootstrap) != info.st_size:
            raise ReleaseError("trusted root changed while reading")
        return bootstrap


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


def stage_update(
    root: Path, feed: Path | PeerFeed, state: Path, core_revision: str, min_sequence: int,
    *, prepare_package: bool = False, managed: Path | None = None, scheduled: bool = False,
) -> dict:
    if not GIT_REVISION.fullmatch(core_revision) or min_sequence < 1:
        raise ReleaseError("locally enrolled Core revision and release sequence required")
    if scheduled and managed is None:
        raise ReleaseError("scheduled selection requires an enrolled Mail installation")
    local_state = state.resolve()
    if isinstance(feed, Path):
        local_feed = feed.resolve()
        if (local_state.is_relative_to(local_feed) or local_feed.is_relative_to(local_state)
                or root.resolve().is_relative_to(local_feed)):
            raise ReleaseError("the feed must be separate from local trust and state")
    elif feed.cache is not None:
        cache = feed.cache.resolve()
        if local_state.is_relative_to(cache) or cache.is_relative_to(local_state) or root.resolve().is_relative_to(cache):
            raise ReleaseError("the Core cache must be separate from local trust and state")
    bootstrap = read_bootstrap(root, scheduled=scheduled)
    if not 0 < len(bootstrap) <= MAX_ROOT_BYTES:
        raise ReleaseError("invalid trusted root size")
    owner_directory(state)
    with directory(state) as state_fd:
        fcntl.flock(state_fd, fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(dir=state) as work_dir:
            work = Path(work_dir)
            pin_bootstrap(state, work, state_fd, bootstrap)
            with update_feed(feed, work) as fetcher:
                release = verify_and_stage(
                    fetcher, bootstrap, state, state_fd, work, core_revision, min_sequence,
                    prepare_package=prepare_package or managed is not None,
                    require_managed=managed is not None,
                )
            if managed is not None:
                scripts = str(Path(__file__).resolve().parent)
                sys.path.insert(0, scripts)
                try:
                    from mail_managed_install import activate_verified_bundle
                finally:
                    sys.path.remove(scripts)
                archive = state / f'{release["sha256"]}.tar.gz'
                prepared = state / "packages" / release["sha256"]
                activate_verified_bundle(managed, archive, prepared, release, scheduled=scheduled)
            return release


def same_release_sequence(previous: dict, offered: dict) -> bool:
    if "rollout_percent" in previous and "rollout_percent" in offered:
        return {key: value for key, value in previous.items() if key != "rollout_percent"} == {
            key: value for key, value in offered.items() if key != "rollout_percent"
        }
    return previous == offered


def verify_and_stage(
    fetcher: FetcherInterface, bootstrap: bytes, state: Path, state_fd: int,
    work: Path, core_revision: str, min_sequence: int, *, prepare_package: bool, require_managed: bool,
) -> dict:
    metadata = state / "metadata"
    owner_directory(metadata)
    updater = Updater(
        str(metadata), f"https://{UPDATE_HOST}/metadata/",
        target_base_url=f"https://{UPDATE_HOST}/targets/",
        fetcher=fetcher, bootstrap=bootstrap,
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
    if require_managed and release.get("managed_protocol") != 1:
        raise ReleaseError("the signed release does not authorize managed selection")

    receipt = state / "staged.json"
    if receipt.exists():
        previous = json.loads(receipt.read_bytes())
        if (release["sequence"] < previous["sequence"] or (release["sequence"] == previous["sequence"]
                and not same_release_sequence(previous, release))):
            raise ReleaseError("paired Mail release is older or reused a sequence")

    package = state / f'{release["sha256"]}.tar.gz'
    verified = package
    if updater.find_cached_target(target, str(package)) is None:
        verified = work / "download.tar.gz"
        updater.download_target(target, str(verified))

    if prepare_package:
        installer = runpy.run_path(str(Path(__file__).with_name("peer_draft_install.py").resolve()))
        destination = state / "packages" / release["sha256"]
        installer["prepare_verified_bundle"](verified, destination, release["sha256"], release["length"])
        os.fsync(state_fd)

    if verified != package:
        with verified.open("rb") as stream:
            os.fsync(stream.fileno())
        os.replace(verified, package)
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
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--feed", type=Path)
    source.add_argument("--peer-publisher")
    parser.add_argument("--core-cli", type=Path)
    parser.add_argument("--control-socket", type=Path)
    parser.add_argument("--peer-cache", type=Path)
    parser.add_argument("--peer-min-revision", type=int)
    parser.add_argument("--reuse-peer-cache", action="store_true")
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--core-revision", required=True)
    parser.add_argument("--min-sequence", required=True, type=int)
    parser.add_argument("--prepare-package", action="store_true", help="prepare the verified files for activation")
    parser.add_argument("--managed-root", type=Path, help="select the verified package for an enrolled Thunderbird installation")
    args = parser.parse_args()
    peer_args = (args.core_cli, args.control_socket, args.peer_cache, args.peer_min_revision)
    if args.peer_publisher is not None and any(value is None for value in peer_args):
        parser.error("--peer-publisher requires --core-cli, --control-socket, --peer-cache and --peer-min-revision")
    if args.feed is not None and (any(value is not None for value in peer_args) or args.reuse_peer_cache):
        parser.error("Core and cache options require --peer-publisher")
    os.umask(0o077)
    try:
        feed = args.feed or PeerFeed(
            args.core_cli, args.control_socket, args.peer_cache, args.peer_publisher,
            args.peer_min_revision, args.reuse_peer_cache,
        )
        stage = stage_update(
            args.trusted_root, feed, args.state, args.core_revision, args.min_sequence,
            prepare_package=args.prepare_package, managed=args.managed_root,
        )
    except (exceptions.RepositoryError, exceptions.DownloadError, OSError, ValueError,
            TypeError, KeyError, zipfile.BadZipFile) as exc:
        print(f"Mail update refused: {exc}", file=sys.stderr)
        return 1
    result = {"state": "verified", **stage}
    if args.managed_root is not None:
        result.update(state="selected", package=str(args.managed_root / "current/package"))
    elif args.prepare_package:
        result.update(state="prepared", package=str(args.state / "packages" / stage["sha256"]))
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
