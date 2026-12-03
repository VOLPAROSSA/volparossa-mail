# SPDX-License-Identifier: GPL-3.0-only

import json
import os
from pathlib import Path
import socket
import subprocess
import sys

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / "scripts"))
from smoke_stalwart import require
from smoke_thunderbird_stalwart import PREFERENCES, port_open, retire, stage_thunderbird
from thunderbird_import_ui import wait_for
import thunderbird_owner_inbox as reader

MESSAGE_ID = "gateway-queued@example.test"
SUBJECT = "Recovered by the owner gateway"
BODY = "This synthetic message waited in the gateway queue."


def exercise(work: Path, owner: str, password: str, progress: dict[str, str]) -> dict:
    require(os.geteuid() != 0 and socket.if_nameindex() == [(1, "lo")], "isolated-gateway-reader")
    require(not port_open(2828), "existing-thunderbird")
    os.umask(0o077)
    pins = json.loads((SOURCE / "third_party/thunderbird-extension-smoke.json").read_bytes())["runtime_inputs"]
    archive = Path("/inputs/thunderbird.tar.xz")
    require(archive.stat().st_size == pins["distribution_bytes"], "thunderbird-archive")
    stage_thunderbird(archive, work, pins)
    progress["phase"] = "imap-trust"
    profile = reader.open_profile(work, work / "imap-ca.pem", PREFERENCES)
    progress["phase"] = "thunderbird-launch"
    with subprocess.Popen(["dbus-run-session", "--", work / "thunderbird/thunderbird", "--no-remote",
                           "--profile", profile, "--marionette", "--remote-allow-system-access"],
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          start_new_session=True) as client:
        try:
            wait_for(lambda: port_open(2828) or client.poll() is not None, 35)
            require(client.poll() is None, "thunderbird-launch")
            receipt = reader.read(owner, password, progress, subject=SUBJECT, body=BODY, message_id=MESSAGE_ID)
            progress["phase"] = "thunderbird-exit"
            require(client.wait(timeout=30) == 0 and not port_open(2828), "thunderbird-exit")
        finally:
            require(retire(client), "thunderbird-process-group")
    return receipt | {"passed": True, "thunderbird_sha512": pins["distribution_sha512"], "clean_exit": True}


if __name__ == "__main__":
    progress = {"phase": "thunderbird-stage"}
    try:
        work, owner = sys.argv[1:]
        password = sys.stdin.readline(1026).removesuffix("\n")
        require(bool(password) and not sys.stdin.read(1), "reader-password-input")
        print(json.dumps(exercise(Path(work), owner, password, progress)))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print(json.dumps({"passed": False, "phase": progress["phase"]}))
        sys.exit(1)
