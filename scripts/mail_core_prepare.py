# SPDX-License-Identifier: GPL-3.0-only
import json
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from typing import Final

from mail_core_setup import (
    CORE, SOCKET, CoreSetupError, CoreState, installed_core, private_credential, private_parent,
    run_program,
)
from peer_draft_install import read_owner_file, sync_directory, write_record

IDENTITY_DIRECTORY: Final = "paired-core"
IDENTITY: Final = "identity.key"
PASSPHRASE: Final = "passphrase"
CONFIG: Final = "core.json"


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
