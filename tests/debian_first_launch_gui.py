#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Exercise the unpacked Mail launcher in the disposable owner's X11 session."""

import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import zipfile

from smoke_thunderbird_stalwart import retire
from thunderbird_import_ui import Display, wait_for

PACKAGE = Path("/usr/lib/volparossa-mail")
LAUNCHER = "/usr/bin/volparossa-mail"
ADDON = "volparossa-peer-draft@volparossa.local"
HOST = "org.volparossa.peer_mail"
XPI = PACKAGE / "app/volparossa-peer-draft.xpi"


def visible_window(process: subprocess.Popen[bytes]) -> int | None:
    if process.poll() is not None:
        raise RuntimeError(f"packaged launcher stopped with status {process.returncode}")
    result = subprocess.run(["xdotool", "search", "--onlyvisible", "--class", "[Tt]hunderbird"],
                            capture_output=True, check=False, timeout=3)
    if result.returncode == 1 and not result.stdout:
        return None
    result.check_returncode()
    for window in result.stdout.splitlines():
        lookup = subprocess.run(["xdotool", "getwindowpid", window], capture_output=True, timeout=3)
        if lookup.returncode or not lookup.stdout.strip().isdigit():
            continue
        pid = int(lookup.stdout)
        try:
            executable = Path(f"/proc/{pid}/exe").resolve(strict=True)
            if (os.getpgid(pid) == process.pid and executable.parent == PACKAGE / "runtime/thunderbird"
                    and executable.name in {"thunderbird", "thunderbird-bin"}):
                return int(window)
        except (FileNotFoundError, ProcessLookupError):
            continue
    return None


def active_addon(profile: Path, version: str) -> bool:
    database = profile / "extensions.json"
    if not database.is_file():
        return False
    addons = [item for item in json.loads(database.read_bytes())["addons"] if item["id"] == ADDON]
    return (len(addons) == 1 and addons[0]["version"] == version and addons[0]["active"] is True
            and addons[0]["userDisabled"] is False and addons[0]["appDisabled"] is False)


def verify_registration(profile: Path) -> None:
    state, = profile.parent.glob(".volparossa-mail-*")
    record = json.loads((state / "enrollment.json").read_bytes())
    info = profile.stat()
    assert record["phase"] == "prepared" and record["profile"] == str(profile)
    assert (record["profile_device"], record["profile_inode"]) == (info.st_dev, info.st_ino)
    directory = state / "home/.mozilla/native-messaging-hosts"
    registration = json.loads((directory / f"{HOST}.json").read_bytes())
    bridge = PACKAGE / "app/integration/peer-mail/thunderbird-host.py"
    assert registration["name"] == HOST and registration["type"] == "stdio"
    assert registration["allowed_extensions"] == [ADDON] and registration["path"] == str(bridge)
    assert os.access(bridge, os.X_OK)
    assert (directory / f"{HOST}.node").readlink() == PACKAGE / "runtime/node/bin/node"
    assert not (Path.home() / ".mozilla/native-messaging-hosts").exists()
    print("Selected profile inode, private native registration, host executable and Node binding verified.", flush=True)


def capture_address_book(screenshot: Path) -> None:
    subprocess.run(["scrot", screenshot], check=True, timeout=10)
    initial_frame = screenshot.read_bytes()
    subprocess.run(["xdotool", "key", "--clearmodifiers", "ctrl+shift+b"], check=True, timeout=5)

    def frame_changed() -> bool:
        screenshot.unlink()
        subprocess.run(["scrot", screenshot], check=True, timeout=10)
        return screenshot.read_bytes() != initial_frame

    wait_for(frame_changed, 15)
    screenshot.chmod(0o644)
    print("The X11 view changed after opening the local Address Book.", flush=True)


def exercise(profile: Path) -> None:
    with zipfile.ZipFile(XPI) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["browser_specific_settings"]["gecko"]["id"] == ADDON
    profile.mkdir(mode=0o700)
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        [LAUNCHER, "--profile", profile], stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=errors, start_new_session=True,
    ) as app:
        try:
            print("Waiting for the packaged Thunderbird window on the fresh profile.", flush=True)
            window = wait_for(lambda: visible_window(app), 50)
            screen = Display()
            try:
                screen.x.XSetInputFocus(screen.display, window, 2, 0)
                screen.x.XSync(screen.display, 0)
                assert screen.focused_window() == window
            finally:
                screen.x.XCloseDisplay(screen.display)
            print("Focused a visible X11 window owned by the packaged Thunderbird process.", flush=True)
            wait_for(lambda: active_addon(profile, manifest["version"]), 45)
            installed = profile / "extensions" / f"{ADDON}.xpi"
            assert installed.read_bytes() == XPI.read_bytes()
            assert app.poll() is None
            print(f"Paired add-on active, version {manifest['version']}, XPI SHA-256 "
                  f"{hashlib.sha256(installed.read_bytes()).hexdigest()}.", flush=True)
            verify_registration(profile)
            capture_address_book(Path("/evidence/first-launch.png"))
        except (AssertionError, OSError, RuntimeError, subprocess.SubprocessError):
            log_end = errors.seek(0, os.SEEK_END)
            errors.seek(max(0, log_end - 4096))
            print(errors.read(4096).decode("utf-8", errors="replace"), file=sys.stderr, flush=True)
            raise
        finally:
            assert retire(app), "Thunderbird process group did not exit"
            print("Thunderbird process group exited.", flush=True)


if __name__ == "__main__":
    assert os.getuid() != 0 and socket.if_nameindex() == [(1, "lo")]
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=Path.home()) as private:
        exercise(Path(private) / "profile")
    print("PASS packaged Mail first launch on isolated Debian 13 amd64.", flush=True)
