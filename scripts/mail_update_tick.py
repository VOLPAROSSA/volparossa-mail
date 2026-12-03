# SPDX-License-Identifier: GPL-3.0-only

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import grp
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys
import tempfile
import zipfile

from tuf.api import exceptions

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from mail_managed_install import ManagedSelectionDeferred
from mail_update import PeerFeed, stage_update
from peer_draft_install import owner_directory, parse_record, read_owner_file, write_record

PATH_FIELDS = ("trusted_root", "state", "managed_root", "core_cli", "control_socket")
DEFERRED_REASONS = {"paused", "profile_busy", "awaiting_health", "awaiting_recovery", "outside_rollout",
                    "rollout_not_authorized", "recovery_not_applicable"}


@dataclass(frozen=True, slots=True)
class TickConfig:
    trusted_root: Path
    state: Path
    managed_root: Path
    core_cli: Path
    control_socket: Path
    publisher_key: str
    min_feed_revision: int
    core_revision: str
    min_sequence: int


def canonical_path(value: str) -> Path:
    if not isinstance(value, str):
        raise ValueError("a configured Mail update path is invalid")
    path = Path(value)
    if not path.is_absolute() or str(path) != value or path.resolve() != path:
        raise ValueError("Mail update paths must be canonical and absolute")
    return path


def read_config(path: Path) -> TickConfig:
    canonical_path(str(path))
    config = parse_record(read_owner_file(path, 16 * 1024, private=True))
    fields = {*PATH_FIELDS, "publisher_key", "min_feed_revision", "core_revision", "min_sequence"}
    if not isinstance(config, dict) or set(config) != fields:
        raise ValueError("invalid Mail update configuration fields")
    paths = {field: canonical_path(config[field]) for field in PATH_FIELDS}
    if (not isinstance(config["publisher_key"], str) or not re.fullmatch(r"[0-9a-f]{64}", config["publisher_key"])
            or not isinstance(config["core_revision"], str) or not re.fullmatch(r"[0-9a-f]{40}", config["core_revision"])
            or type(config["min_feed_revision"]) is not int or not 1 <= config["min_feed_revision"] <= 2**64 - 1
            or type(config["min_sequence"]) is not int or config["min_sequence"] < 1):
        raise ValueError("invalid Mail update authority or minimum version")
    core = paths["core_cli"].stat()
    if (not stat.S_ISREG(core.st_mode) or core.st_uid not in (0, os.getuid())
            or core.st_mode & 0o022 or not os.access(paths["core_cli"], os.X_OK)):
        raise ValueError("Mail updates require a safe selected Core executable")
    return TickConfig(**paths, publisher_key=config["publisher_key"], min_feed_revision=config["min_feed_revision"],
                      core_revision=config["core_revision"], min_sequence=config["min_sequence"])


def packaged_control_socket(path: Path, info: os.stat_result) -> bool:
    if stat.S_IMODE(info.st_mode) != 0o660:
        return False
    try:
        agent = pwd.getpwnam("volparossa").pw_uid
        operators = grp.getgrnam("volparossa-users").gr_gid
    except KeyError:
        return False
    if info.st_uid != agent or info.st_gid != operators or operators not in {os.getegid(), *os.getgroups()}:
        return False
    for ancestor in reversed(path.parent.parents):
        directory = ancestor.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid not in (0, agent)
                or directory.st_mode & 0o022):
            return False
    parent = path.parent.lstat()
    return (stat.S_ISDIR(parent.st_mode) and parent.st_uid == agent and parent.st_gid == operators
            and stat.S_IMODE(parent.st_mode) == 0o750)


def uses_packaged_control_socket(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if stat.S_ISSOCK(info.st_mode):
        if info.st_uid == os.getuid() and not info.st_mode & 0o077:
            return False
        if packaged_control_socket(path, info):
            return True
    raise ValueError("unsafe selected Core control socket")


@contextmanager
def schedule_lock(root: Path):
    fd = os.open(root / "schedule.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        info = os.fstat(lock.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("invalid Mail update schedule lock")
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def tick(config: TickConfig, runtime: Path) -> dict[str, str]:
    canonical_path(str(runtime))
    separate = (config.state, config.managed_root, runtime)
    if any(first.is_relative_to(second) for first in separate for second in separate if first != second):
        raise ValueError("Mail update state, installation and runtime must be separate")
    if len(set(separate)) != len(separate) or config.trusted_root.is_relative_to(runtime):
        raise ValueError("Mail update state, installation and runtime must be separate")
    owner_directory(config.managed_root, private=True)
    config.state.mkdir(mode=0o700, exist_ok=True)
    runtime.mkdir(mode=0o700, exist_ok=True)
    owner_directory(config.state, private=True)
    owner_directory(runtime, private=True)
    with schedule_lock(config.managed_root) as acquired:
        if not acquired:
            return {"state": "deferred", "reason": "tick_busy"}
        try:
            if os.path.lexists(config.managed_root / "paused"):
                result = {"state": "deferred", "reason": "paused"}
            else:
                packaged = uses_packaged_control_socket(config.control_socket)
                with tempfile.TemporaryDirectory(prefix="feed-", dir=runtime) as temporary:
                    cache = None if packaged else Path(temporary) / "cache"
                    feed = PeerFeed(config.core_cli, config.control_socket, cache, config.publisher_key,
                                    config.min_feed_revision)
                    release = stage_update(config.trusted_root, feed, config.state, config.core_revision,
                                           config.min_sequence, managed=config.managed_root, scheduled=True)
                    sha = release["sha256"]
                    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
                        raise ValueError("the selected Mail release has no valid digest")
                    result = {"state": "selected", "sha256": sha}
        except ManagedSelectionDeferred as deferred:
            result = {"state": "failed"}
            if deferred.reason in DEFERRED_REASONS:
                result = {"state": "deferred", "reason": deferred.reason}
        except (exceptions.RepositoryError, exceptions.DownloadError, OSError, ValueError, TypeError, KeyError,
                zipfile.BadZipFile):
            result = {"state": "failed"}
        write_record(config.state / "last-attempt.json", json.dumps(result, sort_keys=True).encode("ascii"), replace=True)
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Check the enrolled paired Mail release through Core once")
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--runtime-directory", required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        result = tick(read_config(args.config), args.runtime_directory)
    except (OSError, ValueError, TypeError, KeyError):
        result = {"state": "failed"}
    print(json.dumps(result, sort_keys=True))
    return int(result["state"] == "failed")


if __name__ == "__main__":
    raise SystemExit(main())
