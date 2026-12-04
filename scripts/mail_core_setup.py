#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only

import argparse
from dataclasses import asdict, dataclass
from enum import StrEnum
import grp
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
from typing import Final, Literal

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from mail_core_socket import uses_packaged_control_socket
from peer_draft_install import owner_directory, read_owner_file, write_record

CORE: Final = Path("/usr/bin/volparossa")
DNS_WORKER: Final = Path("/usr/libexec/volparossa-dns-worker")
SOCKET: Final = Path("/run/volparossa/control/agent.sock")
QUERY: Final = Path("/usr/bin/dpkg-query")
CONTRACT: Final = "volparossa-core-apps (= 1)"
ENVIRONMENT: Final = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}


class CoreState(StrEnum):
    MISSING = "missing"
    INCOMPATIBLE = "incompatible"
    SERVICE_NEEDED = "service_needed"
    ACCESS_NEEDED = "access_needed"
    SETUP_NEEDED = "setup_needed"
    CONNECTED = "connected"


@dataclass(frozen=True, slots=True)
class CoreReport:
    state: CoreState
    reason: str
    package_version: str | None = None
    network_connected: bool = False


class CoreSetupError(ValueError):
    def __init__(self, state: CoreState, reason: str) -> None:
        super().__init__(reason)
        self.state = state
        self.reason = reason


def trusted_program(path: Path) -> None:
    for ancestor in reversed(path.parents):
        info = ancestor.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise CoreSetupError(CoreState.INCOMPATIBLE, "unsafe_package_path")
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
            or info.st_mode & 0o022 or not os.access(path, os.X_OK)):
        raise CoreSetupError(CoreState.INCOMPATIBLE, "unsafe_package_executable")


def run_program(arguments: list[str]) -> subprocess.CompletedProcess[bytes]:
    trusted_program(Path(arguments[0]))
    return subprocess.run(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=ENVIRONMENT, timeout=15, check=False)


@dataclass(frozen=True, slots=True)
class PackageMetadata:
    version: str
    provides: tuple[str, ...]


def package_metadata(package: Literal["volparossa", "volparossa-private-dns-worker"]) -> PackageMetadata:
    result = run_program([str(QUERY), "--show",
                          "--showformat=${db:Status-Status}\t${db:Status-Eflag}\t"
                          "${Architecture}\t${Version}\t${Provides}\n", package])
    missing = f"dpkg-query: no packages found matching {package}\n".encode("ascii")
    if result.returncode == 1 and not result.stdout and result.stderr == missing:
        raise CoreSetupError(CoreState.MISSING, "core_package_missing")
    if (result.returncode or result.stderr or len(result.stdout) > 4096 or not result.stdout.isascii()
            or result.stdout.count(b"\n") != 1 or not result.stdout.endswith(b"\n")):
        raise CoreSetupError(CoreState.INCOMPATIBLE, "invalid_package_metadata")
    fields = result.stdout.decode("ascii").rstrip("\n").split("\t")
    if len(fields) == 5 and fields[:2] == ["config-files", "ok"]:
        raise CoreSetupError(CoreState.MISSING, "core_package_missing")
    if (len(fields) != 5 or fields[:2] != ["installed", "ok"] or fields[2] != "amd64"
            or re.fullmatch(r"[0-9][0-9A-Za-z.+:~_-]{0,127}", fields[3]) is None):
        raise CoreSetupError(CoreState.INCOMPATIBLE, "core_package_incomplete")
    provides = tuple(entry.strip() for entry in fields[4].split(",") if entry.strip())
    if package == "volparossa" and CONTRACT not in provides:
        raise CoreSetupError(CoreState.INCOMPATIBLE, "core_contract_unsupported")
    return PackageMetadata(fields[3], provides)


def require_core_executable(path: Path) -> None:
    trusted_program(path)
    owner = run_program([str(QUERY), "--search", str(path)])
    if owner.returncode or owner.stderr or owner.stdout != f"volparossa: {path}\n".encode("ascii"):
        raise CoreSetupError(CoreState.INCOMPATIBLE, "core_executable_unowned")


def installed_core() -> str:
    release = platform.freedesktop_os_release()
    if release.get("ID") != "debian" or release.get("VERSION_ID") != "13" or platform.machine() != "x86_64":
        raise CoreSetupError(CoreState.INCOMPATIBLE, "platform_unsupported")
    core = package_metadata("volparossa")
    dns = [entry for entry in core.provides if re.match(r"volparossa-core-dns(?![a-z0-9+.-])", entry)]
    if dns:
        if dns != ["volparossa-core-dns (= 1)"]:
            raise CoreSetupError(CoreState.INCOMPATIBLE, "core_contract_unsupported")
        try:
            require_core_executable(DNS_WORKER)
        except FileNotFoundError:
            raise CoreSetupError(CoreState.INCOMPATIBLE, "core_companion_unavailable") from None
    else:
        try:
            companion = package_metadata("volparossa-private-dns-worker")
        except CoreSetupError:
            raise CoreSetupError(CoreState.INCOMPATIBLE, "core_companion_unavailable") from None
        if companion.version != core.version:
            raise CoreSetupError(CoreState.INCOMPATIBLE, "core_companion_version_differs")
    require_core_executable(CORE)
    for operation in ("send", "fetch", "verify-invitation", "verify-import-acks", "confirm-import"):
        supported = run_program([str(CORE), "content", "mailbox", operation, "--help"])
        if supported.returncode or not 0 < len(supported.stdout) <= 65536:
            raise CoreSetupError(CoreState.INCOMPATIBLE, "mailbox_commands_unsupported")
    return core.version


def probe() -> CoreReport:
    version = None
    try:
        version = installed_core()
        try:
            operators = grp.getgrnam("volparossa-users").gr_gid
        except KeyError:
            raise CoreSetupError(CoreState.SETUP_NEEDED, "core_operator_group_missing") from None
        if operators not in {os.getegid(), *os.getgroups()}:
            raise CoreSetupError(CoreState.ACCESS_NEEDED, "operator_session_access_needed")
        try:
            packaged = uses_packaged_control_socket(SOCKET)
        except PermissionError:
            raise CoreSetupError(CoreState.ACCESS_NEEDED, "control_socket_access_needed") from None
        except ValueError:
            raise CoreSetupError(CoreState.INCOMPATIBLE, "control_socket_unsafe") from None
        if not packaged:
            raise CoreSetupError(CoreState.SERVICE_NEEDED, "core_service_unavailable")
        response = run_program([str(CORE), "--control-socket", str(SOCKET), "status"])
        if response.returncode:
            raise CoreSetupError(CoreState.SERVICE_NEEDED, "core_status_unavailable")
        if (len(response.stdout) > 4096
                or not re.fullmatch(rb"connected: (true|false)\nactive peers: [0-9]+\ncandidate pool: [0-9]+\n"
                                    rb"active contexts: [0-9]+\nMPTCP subflows: [0-9]+\nMPQUIC paths: [0-9]+\n",
                                    response.stdout)):
            raise CoreSetupError(CoreState.INCOMPATIBLE, "core_status_unsupported")
        return CoreReport(CoreState.CONNECTED, "shared_core_available", version,
                          response.stdout.startswith(b"connected: true\n"))
    except CoreSetupError as error:
        return CoreReport(error.state, error.reason, version)
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return CoreReport(CoreState.SETUP_NEEDED, "core_inspection_unavailable", version)


def private_credential(path: Path) -> None:
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise CoreSetupError(CoreState.SETUP_NEEDED, "credential_path_unsafe")
    private_parent(path.parent)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 1024 * 1024):
        raise CoreSetupError(CoreState.SETUP_NEEDED, "credential_file_unsafe")


def private_parent(path: Path, *, private: bool = True) -> None:
    owner_directory(path, private=private)
    chain = [*reversed(path.parents), path]
    for index, ancestor in enumerate(chain):
        info = ancestor.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid()):
            raise CoreSetupError(CoreState.SETUP_NEEDED, "private_directory_unsafe")
        if info.st_mode & 0o022:
            if not (info.st_mode & stat.S_ISVTX and index + 1 < len(chain)
                    and chain[index + 1].lstat().st_uid in (0, os.getuid())):
                raise CoreSetupError(CoreState.SETUP_NEEDED, "private_directory_replaceable")


@dataclass(frozen=True, slots=True)
class MailCoreConfig:
    config: Path
    identity: Path
    passphrase: Path


MAX_PAIRING_CONFIG_BYTES = 8192


def attach(selection: MailCoreConfig) -> CoreReport:
    report = probe()
    if report.state != CoreState.CONNECTED:
        return report
    try:
        private_credential(selection.identity)
        private_credential(selection.passphrase)
        destination = selection.config
        if not destination.is_absolute() or destination.resolve() != destination:
            raise CoreSetupError(CoreState.SETUP_NEEDED, "config_path_unsafe")
        private_parent(destination.parent)
        raw = json.dumps({"executable": str(CORE), "socket": str(SOCKET),
                          "identity": str(selection.identity), "passphrase": str(selection.passphrase)},
                         sort_keys=True).encode("ascii")
        if len(raw) > MAX_PAIRING_CONFIG_BYTES:
            raise CoreSetupError(CoreState.SETUP_NEEDED, "mail_config_too_large")
        if os.path.lexists(destination):
            if read_owner_file(destination, MAX_PAIRING_CONFIG_BYTES, private=True) != raw:
                raise CoreSetupError(CoreState.SETUP_NEEDED, "config_already_exists")
        else:
            write_record(destination, raw, replace=False)
        return report
    except CoreSetupError as error:
        return CoreReport(error.state, error.reason, report.package_version)
    except (OSError, ValueError):
        return CoreReport(CoreState.SETUP_NEEDED, "mail_config_unavailable", report.package_version)


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect or attach Mail to the shared Debian Core installation")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("status")
    attach_parser = actions.add_parser("attach")
    attach_parser.add_argument("--config", type=Path, required=True)
    attach_parser.add_argument("--identity", type=Path, required=True)
    attach_parser.add_argument("--passphrase-file", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    if os.getuid() == 0 or os.getuid() != os.geteuid():
        result = CoreReport(CoreState.ACCESS_NEEDED, "run_as_mail_owner")
    elif args.action == "status":
        result = probe()
    else:
        result = attach(MailCoreConfig(args.config, args.identity, args.passphrase_file))
    print(json.dumps(asdict(result), sort_keys=True))
    return int(result.state != CoreState.CONNECTED)


if __name__ == "__main__":
    raise SystemExit(main())
