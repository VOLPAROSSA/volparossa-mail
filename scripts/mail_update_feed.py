# SPDX-License-Identifier: GPL-3.0-only

import argparse
from collections.abc import Iterator
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import zipfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from tuf.api import exceptions
from tuf.ngclient.fetcher import FetcherInterface

from mail_update import (
    ArchiveFetcher, DirectoryFetcher, GIT_REVISION, MAX_FEED_BYTES, MAX_FEED_FILES,
    PEER_FEED_NAME, PEER_FEED_TYPE, ReleaseError, SHA256, bound_feed_directory, directory,
    feed_path, owner_directory, pin_bootstrap, read_bootstrap, verify_and_stage,
)


@dataclass(frozen=True)
class ExpectedRelease:
    core_revision: str
    mail_revision: str
    sequence: int
    rollout_percent: int
    archive_sha256: str
    recovery_for: str | None

    def check(self, release: dict) -> None:
        if (release.get("managed_protocol") != 1
                or release.get("source_revision") != self.mail_revision
                or release.get("sequence") != self.sequence
                or release.get("rollout_percent") != self.rollout_percent
                or release.get("sha256") != self.archive_sha256
                or release.get("recovery_for") != self.recovery_for):
            raise ReleaseError("signed Mail offer differs from the selected release and rollout")


class RecordedFeed(DirectoryFetcher):
    def __init__(self, feed_fd: int):
        super().__init__(feed_fd)
        self.members: dict[str, bytes] = {}
        self.size = 0

    def _fetch(self, url: str) -> Iterator[bytes]:
        kind, filename = feed_path(url)
        name = f"{kind}/{filename}"
        if name not in self.members:
            data = bytearray()
            for block in super()._fetch(url):
                if self.size + len(data) + len(block) > MAX_FEED_BYTES:
                    raise ReleaseError("Mail peer feed exceeds the size limit")
                data.extend(block)
            if len(self.members) >= MAX_FEED_FILES:
                raise ReleaseError("Mail peer feed exceeds the file limit")
            self.members[name] = bytes(data)
            self.size += len(data)
        yield self.members[name]


def verify_offer(
    fetcher: FetcherInterface, root: bytes, scratch: Path, expected: ExpectedRelease, *, prepare_package: bool,
) -> None:
    owner_directory(scratch)
    work = scratch / "work"
    work.mkdir(mode=0o700)
    with directory(scratch) as state_fd:
        pin_bootstrap(scratch, work, state_fd, root)
        release = verify_and_stage(
            fetcher, root, scratch, state_fd, work, expected.core_revision, expected.sequence,
            prepare_package=prepare_package, require_managed=True,
        )
    expected.check(release)


def export_archive(root: bytes, feed_fd: int, parent_fd: int, output: Path, expected: ExpectedRelease) -> tuple[int, str]:
    parent = Path(f"/proc/self/fd/{parent_fd}")
    intended_parent = parent.resolve(strict=True)
    feed_directory = Path(f"/proc/self/fd/{feed_fd}").resolve(strict=True)
    info = os.fstat(parent_fd)
    if (not output.name or info.st_uid != os.getuid() or info.st_mode & 0o022
            or os.path.lexists(parent / output.name) or (intended_parent / output.name).is_relative_to(feed_directory)):
        raise ReleaseError("a fresh output in an owner-controlled directory outside the signed feed is required")
    with tempfile.TemporaryDirectory(prefix=".mail-peer-feed-", dir=parent) as temporary:
        workspace = Path(temporary)
        draft = workspace / "feed.zip"
        recorded = RecordedFeed(feed_fd)
        verify_offer(recorded, root, workspace / "source-check", expected, prepare_package=False)
        with draft.open("x+b") as output_stream:
            os.fchmod(output_stream.fileno(), 0o600)
            with zipfile.ZipFile(output_stream, "w", allowZip64=False) as archive:
                for name, data in sorted(recorded.members.items()):
                    member = zipfile.ZipInfo(name, date_time=(2001, 1, 1, 0, 0, 0))
                    member.external_attr = (stat.S_IFREG | 0o644) << 16
                    archive.writestr(member, data)
            length = output_stream.tell()
            if not 0 < length <= MAX_FEED_BYTES:
                raise ReleaseError("Mail peer feed archive exceeds the size limit")
            files = bound_feed_directory(output_stream, length)
            with zipfile.ZipFile(output_stream) as archive:
                verify_offer(ArchiveFetcher(archive, files), root, workspace / "archive-check", expected,
                             prepare_package=True)
            output_stream.seek(0)
            checksum = hashlib.file_digest(output_stream, "sha256").hexdigest()
            os.fsync(output_stream.fileno())
        if parent.resolve(strict=True) != intended_parent or output.parent.resolve(strict=True) != intended_parent:
            raise ReleaseError("Mail peer feed output directory moved during export")
        os.link(draft, output.name, dst_dir_fd=parent_fd, follow_symlinks=False)
        os.fsync(parent_fd)
    return length, checksum


def prepare_feed(root: Path, feed: Path, output: Path, expected: ExpectedRelease) -> dict:
    if (not GIT_REVISION.fullmatch(expected.core_revision) or not GIT_REVISION.fullmatch(expected.mail_revision)
            or not SHA256.fullmatch(expected.archive_sha256) or expected.sequence < 1
            or not 0 <= expected.rollout_percent <= 100
            or (expected.recovery_for is not None and not SHA256.fullmatch(expected.recovery_for))):
        raise ReleaseError("invalid expected Mail release values")
    with directory(feed) as feed_fd, directory(output.parent.resolve(strict=True)) as parent_fd:
        if root.resolve(strict=True).is_relative_to(Path(f"/proc/self/fd/{feed_fd}").resolve(strict=True)):
            raise ReleaseError("the independently trusted root must be outside the signed feed")
        root_bytes = read_bootstrap(root, scheduled=True)
        length, checksum = export_archive(root_bytes, feed_fd, parent_fd, output, expected)
    return {
        "name": PEER_FEED_NAME, "content_type": PEER_FEED_TYPE,
        "feed_bytes": length, "feed_sha256": checksum, "archive_sha256": expected.archive_sha256,
        "sequence": expected.sequence, "rollout_percent": expected.rollout_percent,
        "mail_revision": expected.mail_revision, "core_revision": expected.core_revision,
        "recovery_for": expected.recovery_for,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare an already signed paired Mail update feed for Core.")
    parser.add_argument("--trusted-root", required=True, type=Path)
    parser.add_argument("--feed", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--core-revision", required=True)
    parser.add_argument("--mail-revision", required=True)
    parser.add_argument("--sequence", required=True, type=int)
    parser.add_argument("--rollout-percent", required=True, type=int)
    parser.add_argument("--archive-sha256", required=True)
    parser.add_argument("--recovery-for")
    args = parser.parse_args()
    os.umask(0o077)
    expected = ExpectedRelease(args.core_revision, args.mail_revision, args.sequence, args.rollout_percent,
                               args.archive_sha256, args.recovery_for)
    try:
        receipt = prepare_feed(args.trusted_root, args.feed, args.output, expected)
    except (exceptions.RepositoryError, exceptions.DownloadError, OSError, ValueError, TypeError, KeyError,
            zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        print(f"Mail peer feed refused: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
