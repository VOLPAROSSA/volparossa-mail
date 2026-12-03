# SPDX-License-Identifier: GPL-3.0-only

import argparse
from contextlib import contextmanager
import ctypes
import fcntl
import hashlib
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from peer_draft_install import (
    ADDON_ID, HOST_MEMBER, MAX_MANIFEST_BYTES, NAME, XPI_NAME, check_update_xpi,
    executable, manifest, node_binding, owner_directory, parse_record,
    prepare_verified_bundle, read_owner_file, registration_lock, sync_directory, write_record,
)

AT_FDCWD = -100
RENAME_EXCHANGE = 2
RECORD = "release.json"
ENROLLMENT = "enrollment.json"
HEALTH = "health.json"
COHORT = "cohort"
SIGNAL = Path("integration/signal-mail")
SIGNAL_MODULE = Path("node_modules/@signalapp/libsignal-client/prebuilds/linux-x64/@signalapp+libsignal-client.node")
SIGNAL_MODULE_SHA256 = "e24a9e4c701686327d602944de2fc383bccf1b93c371661dd5998f97d8aed7d4"
MAX_SIGNAL_MODULE_BYTES = 128 * 1024 * 1024
MAX_RECORD_BYTES = 4096
HEALTH_CAPABLE_VERSION = "0.1.7"


class ManagedSelectionDeferred(ValueError):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def refuse_symlink_only_profile_lock(link: Path) -> None:
    try:
        info = link.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1:
        match = re.fullmatch(r"([0-9.]{7,15}):\+[1-9][0-9]{0,9}", os.readlink(link))
        if match is not None:
            try:
                IPv4Address(match[1])
            except ValueError:
                pass
            else:
                return
    raise ManagedSelectionDeferred("profile_busy", "the managed Thunderbird profile has an existing lock")


@contextmanager
def idle_profile(profile: Path):
    owner_directory(profile)
    lock = profile / ".parentlock"
    fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o022):
            raise ValueError("invalid managed Thunderbird profile lock")
        try:
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError) as exc:
            raise ManagedSelectionDeferred("profile_busy", "the managed Thunderbird profile is still open") from exc

        def verify():
            if not os.path.samestat(info, lock.lstat()):
                raise ValueError("the managed Thunderbird profile lock was replaced")
            refuse_symlink_only_profile_lock(profile / "lock")

        verify()
        yield verify
    finally:
        os.close(fd)


def exchange(first: Path, second: Path) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if not hasattr(libc, "renameat2"):
        raise ValueError("this Linux installation cannot exchange Mail package directories atomically")
    rename = libc.renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(AT_FDCWD, os.fsencode(first), AT_FDCWD, os.fsencode(second), RENAME_EXCHANGE) != 0:
        error = ctypes.get_errno()
        raise OSError(error, "could not exchange the managed Mail directories atomically")


def addon_order(version: str) -> tuple[int, ...]:
    parts = tuple(int(part) for part in version.split("."))
    return parts + (0,) * (4 - len(parts))


def assert_enrolled(policy: Path, package: Path, registration: Path) -> None:
    fd = os.open(policy, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid())
                or info.st_mode & 0o022 or not 0 < info.st_size <= 256 * 1024):
            raise ValueError("the managed Thunderbird policy must be a bounded owner-controlled file")
        raw = stream.read(256 * 1024 + 1)
    if len(raw) != info.st_size:
        raise ValueError("the managed Thunderbird policy changed while reading")
    policies = parse_record(raw)["policies"]["ExtensionSettings"]
    expected = {"installation_mode": "normal_installed", "install_url": (package / XPI_NAME).as_uri(),
                "updates_disabled": True}
    if policies.get(ADDON_ID) != expected:
        raise ValueError("Thunderbird is not enrolled for this managed Mail package")
    target = parse_record(read_owner_file(registration / (NAME + ".json"), MAX_MANIFEST_BYTES))
    if target != manifest(executable(package / HOST_MEMBER)):
        raise ValueError("the paired native registration does not use this managed Mail package")
    node_binding(registration)


def describe_enrollment(root: Path, profile: Path, policy: Path) -> dict:
    if any(not path.is_absolute() or path.resolve(strict=True) != path for path in (root, profile, policy)):
        raise ValueError("managed Mail requires canonical enrollment paths")
    if any(path.is_relative_to(root) or root.is_relative_to(path) for path in (profile, policy)):
        raise ValueError("managed Mail packages must be separate from the profile and policy")
    info = profile.stat()
    return {"profile": str(profile), "profile_device": info.st_dev, "profile_inode": info.st_ino, "policy": str(policy)}


def enroll(root: Path, profile: Path, policy: Path) -> None:
    owner_directory(root, private=True)
    record = describe_enrollment(root, profile, policy)
    path = root / ENROLLMENT
    if os.path.lexists(path) and parse_record(read_owner_file(path, MAX_RECORD_BYTES, private=True)) != record:
        raise ValueError("managed Mail is already enrolled for another profile or policy")
    with idle_profile(profile), registration_lock() as registration:
        if describe_enrollment(root, profile, policy) != record:
            raise ValueError("the managed Thunderbird profile changed during enrollment")
        active = root / "current/package"
        owner_directory(active.parent, private=True)
        owner_directory(active, private=True)
        assert_enrolled(policy, active, registration)
        if os.path.lexists(path):
            if parse_record(read_owner_file(path, MAX_RECORD_BYTES, private=True)) != record:
                raise ValueError("managed Mail is already enrolled for another profile or policy")
            return
        raw = json.dumps(record, sort_keys=True).encode()
        if len(raw) > MAX_RECORD_BYTES:
            raise ValueError("the managed Mail enrollment record exceeds its size bound")
        write_record(path, raw, replace=False)


def assert_shared_signal_runtime(root: Path, current: Path, candidate: Path) -> None:
    for package in (current, candidate):
        for folder in (package, package / "integration", package / SIGNAL):
            if os.path.lexists(folder / "node_modules"):
                raise ValueError("managed Mail requires the enrolled shared Node dependencies")
    for name in ("package.json", "package-lock.json"):
        if read_owner_file(current / SIGNAL / name, 512 * 1024) != read_owner_file(
                candidate / SIGNAL / name, 512 * 1024):
            raise ValueError("the new package requires separately provisioned Signal dependencies")
    module = root / SIGNAL_MODULE
    if module.resolve(strict=True) != module:
        raise ValueError("the enrolled shared Signal native module has an unexpected path")
    fd = os.open(module, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022
                or not 0 < info.st_size <= MAX_SIGNAL_MODULE_BYTES):
            raise ValueError("the enrolled shared Signal native module has unsafe permissions or size")
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != SIGNAL_MODULE_SHA256:
        raise ValueError("the enrolled shared Signal native module does not match the pinned build")


def read_health(active: Path, release: dict) -> dict | None:
    if not os.path.lexists(active / HEALTH):
        return None
    receipt = parse_record(read_owner_file(active / HEALTH, MAX_RECORD_BYTES, private=True))
    expected = {"release_sha256": release["sha256"], "addon_version": release["addon_version"],
                "xpi_sha256": release["xpi_sha256"]}
    checked = receipt.get("checked_at_unix")
    if (set(receipt) != {*expected, "result", "checked_at_unix"}
            or any(receipt[key] != value for key, value in expected.items())
            or not re.fullmatch(r"[a-f0-9]{64}", expected["xpi_sha256"])
            or type(checked) is not int or checked <= 0 or receipt.get("result") not in ("passed", "failed")):
        raise ValueError("invalid health receipt for the selected Mail release")
    return receipt


def observed_status(root: Path) -> dict:
    owner_directory(root, private=True)
    with registration_lock(shared=True):
        enrollment = parse_record(read_owner_file(root / ENROLLMENT, MAX_RECORD_BYTES, private=True))
        if describe_enrollment(root, Path(enrollment["profile"]), Path(enrollment["policy"])) != enrollment:
            raise ValueError("the managed Thunderbird profile or policy differs from its enrollment")
        active = root / "current"
        owner_directory(active, private=True)
        status = {"state": "enrolled", "paused": os.path.lexists(root / "paused")}
        if not os.path.lexists(active / RECORD):
            return status
        release = parse_record(read_owner_file(active / RECORD, MAX_RECORD_BYTES, private=True))
        release_hash, version = release["sha256"], release["addon_version"]
        if (type(release.get("managed_protocol")) is not int or release["managed_protocol"] != 1
                or not re.fullmatch(r"[a-f0-9]{64}", release_hash)
                or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", version)):
            raise ValueError("invalid managed Mail release record")
        status.update(state="selected", release_sha256=release_hash, addon_version=version)
        if "recovery_for" in release:
            status["recovery_for"] = release["recovery_for"]
        if receipt := read_health(active, release):
            status.update(state=f"health_check_{receipt['result']}", checked_at_unix=receipt["checked_at_unix"],
                          xpi_sha256=receipt["xpi_sha256"])
        return status


def matches_release(stored: dict | None, expected: dict) -> bool:
    return stored == expected or stored == {key: value for key, value in expected.items() if key != "xpi_sha256"}


def require_eligible_transition(active: Path, before: dict | None, release: dict, prior_version: str) -> None:
    if "recovery_for" in release:
        failed = release["recovery_for"]
        if before is None or failed != before["sha256"]:
            raise ManagedSelectionDeferred("recovery_not_applicable", "the signed recovery does not match the selected Mail release")
        health = read_health(active, before)
        if health is None or health["result"] != "failed":
            raise ManagedSelectionDeferred("recovery_not_applicable", "the selected Mail release has no failed health check for recovery")
    elif addon_order(prior_version) >= addon_order(HEALTH_CAPABLE_VERSION):
        health = read_health(active, before) if before is not None else None
        if health is None or health["result"] != "passed":
            reason = "awaiting_health" if health is None else "awaiting_recovery"
            raise ManagedSelectionDeferred(reason, "the selected Mail release has not passed its health check")


def require_rollout_eligible(root: Path, percent: int) -> None:
    if type(percent) is not int or not 0 <= percent <= 100:
        raise ValueError("invalid managed Mail rollout policy")
    if percent == 100:
        return
    path = root / COHORT
    if os.path.lexists(path):
        cohort = json.loads(read_owner_file(path, 2, private=True))
        if type(cohort) is not int or not 0 <= cohort < 100:
            raise ValueError("invalid managed Mail rollout cohort")
    else:
        cohort = secrets.randbelow(100)
        write_record(path, str(cohort).encode("ascii"), replace=False)
    if cohort >= percent:
        raise ManagedSelectionDeferred("outside_rollout", "this Mail installation is outside the signed rollout")


def activate_verified_bundle(
    root: Path, archive: Path, prepared: Path, release: dict, *, scheduled: bool = False,
) -> None:
    if type(release.get("managed_protocol")) is not int or release["managed_protocol"] != 1:
        raise ValueError("the signed release does not authorize managed selection")
    if scheduled and "rollout_percent" not in release:
        raise ManagedSelectionDeferred("rollout_not_authorized", "the signed release does not authorize scheduled selection")
    owner_directory(root, private=True)
    state = archive.parent.resolve(strict=True)
    if state.is_relative_to(root) or root.is_relative_to(state):
        raise ValueError("managed Mail packages must be separate from update state")
    enrolled = root / ENROLLMENT
    enrollment = parse_record(read_owner_file(enrolled, MAX_RECORD_BYTES, private=True))
    profile, policy = Path(enrollment["profile"]), Path(enrollment["policy"])
    if describe_enrollment(root, profile, policy) != enrollment:
        raise ValueError("the managed Thunderbird profile or policy differs from its enrollment")
    active = root / "current"
    current = active / "package"
    retained = root / ("previous-for-" + release["sha256"])
    xpi = read_owner_file(prepared / XPI_NAME, 2 * 1024 * 1024)
    version = check_update_xpi(xpi)
    if addon_order(version) < addon_order("0.1.6"):
        raise ValueError("the new add-on does not support managed Mail version binding")
    record = {key: value for key, value in release.items() if key != "rollout_percent"}
    record.update(addon_version=version, xpi_sha256=hashlib.sha256(xpi).hexdigest())
    with idle_profile(profile) as verify_profile_lock, registration_lock() as registration:
        if (parse_record(read_owner_file(enrolled, MAX_RECORD_BYTES, private=True)) != enrollment
                or describe_enrollment(root, profile, policy) != enrollment):
            raise ValueError("the managed Thunderbird profile or policy changed")
        if os.path.lexists(root / "paused"):
            raise ManagedSelectionDeferred("paused", "managed Mail activation is paused")
        owner_directory(active, private=True)
        owner_directory(current, private=True)
        assert_enrolled(policy, current, registration)
        assert_shared_signal_runtime(root, current, prepared)
        marker = active / RECORD
        before = parse_record(read_owner_file(marker, MAX_RECORD_BYTES, private=True)) if os.path.lexists(marker) else None
        baseline = {**record, "baseline": True}
        updated_record = baseline if matches_release(before, baseline) else record
        if matches_release(before, updated_record):
            if updated_record == record:
                owner_directory(retained, private=True)
            prepare_verified_bundle(archive, current, release["sha256"], release["length"])
            if before != updated_record:
                write_record(marker, json.dumps(updated_record, sort_keys=True).encode(), replace=True)
            sync_directory(root)
            return
        if "rollout_percent" in release:
            require_rollout_eligible(root, release["rollout_percent"])
        recovering = "recovery_for" in release
        if recovering and before is not None:
            prior_version = before["addon_version"]
        else:
            prior_xpi = read_owner_file(current / XPI_NAME, 2 * 1024 * 1024)
            prior_version = check_update_xpi(prior_xpi)
            if before is not None and (before["addon_version"] != prior_version or (
                    "xpi_sha256" in before and before["xpi_sha256"] != hashlib.sha256(prior_xpi).hexdigest())):
                raise ValueError("the selected Mail add-on differs from its release record")
        if before is None and prior_version == version and not recovering:
            prepare_verified_bundle(archive, current, release["sha256"], release["length"])
            write_record(marker, json.dumps(baseline, sort_keys=True).encode(), replace=False)
            return
        require_eligible_transition(active, before, release, prior_version)
        if addon_order(prior_version) >= addon_order(version) or (
                before is not None and before["sequence"] >= release["sequence"]):
            raise ValueError("managed Mail requires a higher release sequence and add-on version")
        if os.path.lexists(retained):
            owner_directory(retained, private=True)
            retained_record = parse_record(read_owner_file(retained / RECORD, MAX_RECORD_BYTES, private=True))
            if not matches_release(retained_record, record):
                raise ValueError("managed Mail retained slot describes a different release")
            prepare_verified_bundle(archive, retained / "package", release["sha256"], release["length"])
            if retained_record != record:
                write_record(retained / RECORD, json.dumps(record, sort_keys=True).encode(), replace=True)
        else:
            with tempfile.TemporaryDirectory(dir=root) as temp:
                next_slot = Path(temp)
                prepare_verified_bundle(archive, next_slot / "package", release["sha256"], release["length"])
                write_record(next_slot / RECORD, json.dumps(record, sort_keys=True).encode(), replace=False)
                next_slot.rename(retained)
                sync_directory(root)
        if os.path.lexists(root / "paused"):
            raise ManagedSelectionDeferred("paused", "managed Mail activation is paused")
        verify_profile_lock()
        exchange(active, retained)
        sync_directory(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Enroll a managed Thunderbird profile or view its Mail update status")
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    if args.status and (args.profile is not None or args.policy is not None):
        parser.error("--status uses the enrolled profile and policy")
    if not args.status and (args.profile is None or args.policy is None):
        parser.error("enrollment requires --profile and --policy")
    try:
        if args.status:
            print(json.dumps(observed_status(args.root), sort_keys=True))
        else:
            enroll(args.root, args.profile, args.policy)
            print(args.root / ENROLLMENT)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        action = "status" if args.status else "enrollment"
        parser.exit(1, f"Managed Mail {action} refused: {exc}\n")
