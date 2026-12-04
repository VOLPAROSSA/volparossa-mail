# SPDX-License-Identifier: GPL-3.0-only
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
from tempfile import TemporaryDirectory
from typing import Final, Literal

from mail_core_setup import (
    CORE, ENVIRONMENT, SOCKET, CoreSetupError, CoreState, installed_core, package_metadata,
    private_credential, private_parent, run_program, trusted_program,
)
from peer_draft_install import read_owner_file, sync_directory, write_record

IDENTITY_DIRECTORY: Final = "paired-core"
IDENTITY: Final = "identity.key"
PASSPHRASE: Final = "passphrase"
CONFIG: Final = "core.json"
PARTICIPANT: Final = "volparossa-core-participant (= 1)"
USER_UNIT: Final = "volparossa-participant@.service"
SYSTEMCTL: Final = Path("/usr/bin/systemctl")
PENDING_DISCOVERY: Final = "discovery-start-pending"
PENDING_RECORD: Final = b"1\n"
ParticipantStart = Literal[
    "identity_unavailable", "core_update_needed", "waiting_for_desktop_session",
    "desktop_bus_unsafe", "service_instance_invalid", "service_start_requested",
    "service_start_failed", "service_start_timed_out",
]


def prepare_local_identity(state: Path) -> Path:
    installed_core()
    private_parent(state)
    destination = state / IDENTITY_DIRECTORY
    config = destination / CONFIG
    details = {"executable": str(CORE), "socket": str(SOCKET),
               "identity": str(destination / IDENTITY), "passphrase": str(destination / PASSPHRASE)}
    expected = json.dumps(details, sort_keys=True).encode("ascii")
    if os.path.lexists(destination):
        private_parent(destination)
        for path in (destination / IDENTITY, destination / PASSPHRASE, config):
            private_credential(path)
        if read_owner_file(config, 8192, private=True) != expected:
            raise CoreSetupError(CoreState.SETUP_NEEDED, "local_core_config_differs")
        return config

    with TemporaryDirectory(prefix="paired-core-", dir=state) as directory:
        staged = Path(directory)
        write_record(staged / PASSPHRASE, secrets.token_urlsafe(48).encode("ascii") + b"\n", replace=False)
        initialized = run_program([str(CORE), "init", "--identity", str(staged / IDENTITY),
                                   "--passphrase-file", str(staged / PASSPHRASE)])
        if initialized.returncode:
            raise CoreSetupError(CoreState.SETUP_NEEDED, "local_core_identity_creation_failed")
        private_credential(staged / IDENTITY)
        write_record(staged / CONFIG, expected, replace=False)
        staged.rename(destination)
        sync_directory(state)
    return config


def default_pairing_config(state: Path, arguments: list[str]) -> list[str]:
    if arguments[:1] != ["pair"] or any(arg.split("=", 1)[0] == "--core-config" for arg in arguments):
        return arguments
    config = state / IDENTITY_DIRECTORY / CONFIG
    if not os.path.lexists(config):
        return arguments
    private_credential(config)
    return [*arguments, "--core-config", str(config)]


def start_participant(state: Path, runtime: Path) -> ParticipantStart:
    directory = state / IDENTITY_DIRECTORY
    try:
        private_parent(directory)
    except FileNotFoundError:
        return "identity_unavailable"
    if PARTICIPANT not in package_metadata("volparossa").provides:
        return "core_update_needed"
    bus = runtime / "bus"
    try:
        bus_info = bus.lstat()
    except FileNotFoundError:
        return "waiting_for_desktop_session"
    private_parent(runtime)
    if not stat.S_ISSOCK(bus_info.st_mode) or bus_info.st_uid != os.getuid():
        return "desktop_bus_unsafe"
    escaped = run_program(["/usr/bin/systemd-escape", f"--template={USER_UNIT}", "--path", "--", str(directory)])
    if escaped.returncode or len(escaped.stdout) > 256 or not escaped.stdout.isascii():
        return "service_instance_invalid"
    unit = escaped.stdout.decode("ascii").strip()
    if not unit.startswith("volparossa-participant@") or not unit.endswith(".service"):
        return "service_instance_invalid"
    trusted_program(SYSTEMCTL)
    environment = {**ENVIRONMENT, "XDG_RUNTIME_DIR": str(runtime), "DBUS_SESSION_BUS_ADDRESS": f"unix:path={bus}"}
    try:
        process = subprocess.run(
            [str(SYSTEMCTL), "--user", "enable", "--now", "--", unit],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=environment, timeout=15, check=False,
        )
    except subprocess.TimeoutExpired:
        return "service_start_timed_out"
    return "service_start_requested" if process.returncode == 0 else "service_start_failed"


def prepare_participant(state: Path, runtime: Path, *, installing: bool) -> ParticipantStart | None:
    directory = state / IDENTITY_DIRECTORY
    pending = directory / PENDING_DISCOVERY
    if installing:
        private_parent(directory)
        if not os.path.lexists(pending):
            try:
                write_record(pending, PENDING_RECORD, replace=False)
            except FileExistsError:
                private_credential(pending)
    if not os.path.lexists(pending):
        return None
    try:
        private_parent(directory)
        if read_owner_file(pending, len(PENDING_RECORD), private=True) != PENDING_RECORD:
            return "service_start_failed"
        result = start_participant(state, runtime)
    except (OSError, ValueError, subprocess.SubprocessError):
        return "service_start_failed"
    if result == "service_start_requested":
        pending.unlink(missing_ok=True)
        sync_directory(directory)
    return result
