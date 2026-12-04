#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from typing import Final, Iterator, Never

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from mail_core_prepare import default_pairing_config, prepare_local_identity, prepare_participant
from mail_core_setup import private_parent
from mail_managed_install import idle_profile
from peer_draft_install import (
    ADDON_ID, HOST_MEMBER, ROOT, XPI_NAME, check_update_xpi, owner_directory, read_owner_file, write_record,
)

RECORD: Final = "enrollment.json"
LIMIT: Final = 16384
PAIRED_COMMANDS: Final = {
    "core": "scripts/mail_core_setup.py",
    "signal": "integration/signal-mail/cli.mjs",
    "contacts": "integration/peer-mail/contacts.py",
    "receive": "integration/peer-mail/accept.py",
}


class FirstLaunchError(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class FirstLaunch:
    profile: Path
    application: Path
    runtime: Path

    @property
    def state(self) -> Path:
        suffix = hashlib.sha256(os.fsencode(self.profile)).hexdigest()[:16]
        return self.profile.parent / (".volparossa-mail-" + suffix)

    @property
    def policy(self) -> Path:
        return self.binary.parent / "distribution/policies.json"

    @property
    def node(self) -> Path:
        return self.application.parent / "runtime/node/bin/node"

    @property
    def binary(self) -> Path:
        return self.application.parent / "runtime/thunderbird/thunderbird"

    def environment(self) -> dict[str, str]:
        environment = dict(os.environ)
        environment.update(HOME=str(self.state / "home"), XDG_CONFIG_HOME=str(self.state / "config"),
                           XDG_DATA_HOME=str(self.state / "data"), XDG_CACHE_HOME=str(self.state / "cache"),
                           XDG_RUNTIME_DIR=str(self.runtime))
        return environment


def paired_policy(application: Path) -> bytes:
    settings = {"installation_mode": "normal_installed",
                "install_url": (application / XPI_NAME).as_uri(), "updates_disabled": True}
    return json.dumps({"policies": {"ExtensionSettings": {ADDON_ID: settings}}}, sort_keys=True).encode("ascii")


def default_profile(*, create: bool = True) -> Path:
    home = Path.home()
    if not home.is_absolute() or home.resolve(strict=True) != home:
        raise FirstLaunchError("home_directory_unsafe")
    private_parent(home, private=False)
    directory = home
    for name in (".local", "share"):
        directory /= name
        if create:
            directory.mkdir(mode=0o700, exist_ok=True)
        owner_directory(directory)
    for name in ("volparossa-mail", "profile"):
        directory /= name
        if create:
            directory.mkdir(mode=0o700, exist_ok=True)
        owner_directory(directory, private=True)
    return directory


def plan(profile: Path, application: Path, runtime: Path) -> FirstLaunch:
    for path in (profile, application, runtime):
        if not path.is_absolute() or path.resolve() != path:
            raise FirstLaunchError("paths_must_be_canonical")
    private_parent(profile)
    if not stat.S_ISDIR(application.lstat().st_mode):
        raise FirstLaunchError("application_directory_missing")
    return FirstLaunch(profile, application, runtime)


def package_file(path: Path, maximum: int, executable: bool = False) -> bytes:
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise FirstLaunchError("package_path_unsafe")
    chain = list(reversed(path.parents))
    for index, ancestor in enumerate(chain):
        info = ancestor.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid()):
            raise FirstLaunchError("package_directory_unsafe")
        if info.st_mode & 0o022 and not (
                info.st_mode & stat.S_ISVTX and index + 1 < len(chain)
                and chain[index + 1].lstat().st_uid in (0, os.getuid())):
            raise FirstLaunchError("package_directory_replaceable")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as source:
        info = os.fstat(source.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid()) or info.st_nlink != 1
                or info.st_mode & 0o022 or not 0 < info.st_size <= maximum
                or (executable and not os.access(path, os.X_OK))):
            raise FirstLaunchError("package_file_unsafe")
        if executable:
            return b""
        body = source.read(maximum + 1)
        if len(body) != info.st_size:
            raise FirstLaunchError("package_file_changed")
        return body


def existing(path: Path, expected: bytes) -> bool:
    if not os.path.lexists(path):
        return False
    if path.lstat().st_nlink != 1 or read_owner_file(path, LIMIT, private=True) != expected:
        raise FirstLaunchError("existing_enrollment_file_differs")
    return True


def write_once(path: Path, body: bytes) -> None:
    if existing(path, body):
        return
    try:
        write_record(path, body, replace=False)
    except FileExistsError:
        if not existing(path, body):
            raise


def enrollment_record(selection: FirstLaunch, phase: str) -> bytes:
    info = selection.profile.stat()
    value = {"version": 1, "profile": str(selection.profile), "profile_device": info.st_dev,
             "profile_inode": info.st_ino, "application": str(selection.application),
             "runtime": str(selection.runtime), "phase": phase}
    body = json.dumps(value, sort_keys=True).encode("ascii")
    if len(body) > LIMIT:
        raise FirstLaunchError("enrollment_record_oversized")
    return body


def recorded(selection: FirstLaunch) -> bool:
    record = selection.state / RECORD
    if not os.path.lexists(record):
        if {path.name for path in selection.profile.iterdir()} - {".parentlock"}:
            raise FirstLaunchError("profile_is_not_fresh")
        return False
    private_parent(selection.state)
    if record.lstat().st_nlink != 1:
        raise FirstLaunchError("enrollment_record_unsafe")
    raw = read_owner_file(record, LIMIT, private=True)
    if raw not in (enrollment_record(selection, "preparing"), enrollment_record(selection, "prepared")):
        raise FirstLaunchError("profile_enrollment_differs")
    return True


@contextmanager
def enrollment_lock(selection: FirstLaunch) -> Iterator[None]:
    state = selection.state
    if state.exists():
        private_parent(state)
        if not (state / RECORD).exists() and set(path.name for path in state.iterdir()) - {"prepare.lock"}:
            raise FirstLaunchError("unrecognized_enrollment_directory")
    else:
        state.mkdir(mode=0o700, exist_ok=True)
    private_parent(state)
    descriptor = os.open(state / "prepare.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(descriptor, "r+b") as lock:
        info = os.fstat(lock.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise FirstLaunchError("enrollment_lock_unsafe")
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise FirstLaunchError("enrollment_busy") from None
        yield


def prepare(selection: FirstLaunch, *, prepare_core: bool = False) -> None:
    private_parent(selection.profile)
    if not prepare_core:
        private_parent(selection.runtime)
    check_update_xpi(package_file(selection.application / XPI_NAME, 2 * 1024**2))
    for path in (selection.node, selection.binary, selection.application / HOST_MEMBER):
        package_file(path, 256 * 1024**2, executable=True)
    package_file(selection.application / "scripts/peer_draft_install.py", 256 * 1024)
    if package_file(selection.policy, LIMIT) != paired_policy(selection.application):
        raise FirstLaunchError("package_policy_differs")
    recorded(selection)
    with enrollment_lock(selection), idle_profile(selection.profile) as verify_profile:
        record = selection.state / RECORD
        if recorded(selection):
            write_record(record, enrollment_record(selection, "preparing"), replace=True)
        else:
            write_once(record, enrollment_record(selection, "preparing"))
        for name in ("home", "config", "cache", "data"):
            directory = selection.state / name
            directory.mkdir(mode=0o700, exist_ok=True)
            private_parent(directory)
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(selection.application / "scripts/peer_draft_install.py"),
             "register", "--node", str(selection.node)], env=selection.environment(),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15, check=False)
        if result.returncode:
            raise FirstLaunchError("native_registration_failed")
        verify_profile()
        write_record(record, enrollment_record(selection, "prepared"), replace=True)
        if prepare_core:
            prepare_local_identity(selection.state)


def run_paired(selection: FirstLaunch, command: str, arguments: list[str]) -> Never:
    private_parent(selection.state)
    if not existing(selection.state / RECORD, enrollment_record(selection, "prepared")):
        raise FirstLaunchError("prepare_mail_profile_first")
    for name in ("home", "config", "cache", "data"):
        private_parent(selection.state / name)
    script = selection.application / PAIRED_COMMANDS[command]
    package_file(script, 256 * 1024)
    package_file(selection.node, 256 * 1024**2, executable=True)
    environment = selection.environment()
    environment["PATH"] = f"{selection.node.parent}:/usr/bin:/bin"
    environment.pop("NODE_OPTIONS", None)
    environment.pop("NODE_PATH", None)
    if command == "signal":
        executable, flags = selection.node, ["--no-warnings"]
    else:
        executable, flags = Path(sys.executable), ["-I", "-B"]
    if command == "contacts":
        arguments = default_pairing_config(selection.state, arguments)
    os.execve(executable, [str(executable), *flags, str(script), *arguments], environment)


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare and open the package-owned Mail profile")
    parser.add_argument("--profile", type=Path,
                        help="Use an explicit owner-private profile instead of the default profile")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare-only", action="store_true")
    mode.add_argument("--prepare-install", action="store_true",
                      help="Prepare the Mail profile and its local Core identity without opening a window")
    mode.add_argument("--paired", nargs=argparse.REMAINDER, metavar="COMMAND",
                      help="Run core, signal, contacts or receive in this prepared Mail profile")
    args = parser.parse_args()
    if sys.platform != "linux" or os.getuid() == 0 or os.getuid() != os.geteuid():
        parser.error("run Mail from an ordinary Linux desktop account")
    if args.paired is not None and (not args.paired or args.paired[0] not in PAIRED_COMMANDS):
        parser.error("--paired requires core, signal, contacts or receive")
    os.umask(0o077)
    try:
        profile = args.profile if args.profile is not None else default_profile(create=args.paired is None)
        selection = plan(profile, ROOT, Path("/run/user") / str(os.getuid()))
        if args.paired is not None:
            command, *arguments = args.paired
            run_paired(selection, command, arguments)
        prepare(selection, prepare_core=args.prepare_install)
        discovery = "disabled_for_custom_profile"
        if args.profile is None and not args.prepare_only:
            discovery = prepare_participant(selection.state, selection.runtime, installing=args.prepare_install)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, "Mail first launch refused: " + str(error) + "\n")
    if args.prepare_only or args.prepare_install:
        detail = ({"local_core_identity": True, "discovery": discovery}
                  if args.prepare_install else {"native_first_launch_verified": False})
        print(json.dumps({"state": "prepared", **detail}, sort_keys=True))
        return 0
    os.execve(selection.binary, [str(selection.binary), "--no-remote", "--profile", str(selection.profile)],
              selection.environment())


if __name__ == "__main__":
    raise SystemExit(main())
