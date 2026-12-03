#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only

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
DESKTOP_ENTRY = "/usr/share/applications/org.volparossa.Mail.desktop"
LAUNCHER = "/usr/bin/volparossa-mail"
ADDON = "volparossa-peer-draft@volparossa.local"
HOST = "org.volparossa.peer_mail"
XPI = PACKAGE / "app/volparossa-peer-draft.xpi"


def visible_window(process_group: int) -> int | None:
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
            if (os.getpgid(pid) == process_group and executable.parent == PACKAGE / "runtime/thunderbird"
                    and executable.name in {"thunderbird", "thunderbird-bin"}):
                return int(window)
        except (FileNotFoundError, ProcessLookupError):
            continue
    return None


def active_addon(profile: Path, version: str) -> bool:
    database = profile / "extensions.json"
    if not database.is_file():
        return False
    installed = json.loads(database.read_bytes())["addons"]
    assert all(item["id"] != "volparossa-public-ai@volparossa.local" for item in installed)
    addons = [item for item in installed if item["id"] == ADDON]
    return (len(addons) == 1 and addons[0]["version"] == version and addons[0]["active"] is True
            and addons[0]["userDisabled"] is False and addons[0]["appDisabled"] is False)


def verify_registration(profile: Path) -> None:
    state, = profile.parent.glob(".volparossa-mail-*")
    record = json.loads((state / "enrollment.json").read_bytes())
    info = profile.stat()
    assert info.st_uid == os.getuid() and info.st_mode & 0o777 == 0o700
    assert record["phase"] == "prepared" and record["profile"] == str(profile)
    assert (record["profile_device"], record["profile_inode"]) == (info.st_dev, info.st_ino)
    directory = state / "home/.mozilla/native-messaging-hosts"
    assert {path.name for path in directory.glob("*.json")} == {f"{HOST}.json"}
    registration = json.loads((directory / f"{HOST}.json").read_bytes())
    bridge = PACKAGE / "app/integration/peer-mail/thunderbird-host.py"
    assert registration["name"] == HOST and registration["type"] == "stdio"
    assert registration["allowed_extensions"] == [ADDON] and registration["path"] == str(bridge)
    assert os.access(bridge, os.X_OK)
    assert (directory / f"{HOST}.node").readlink() == PACKAGE / "runtime/node/bin/node"
    assert not (Path.home() / ".mozilla/native-messaging-hosts").exists()
    print("Selected profile inode, private native registration, host executable and Node binding verified.", flush=True)


def capture_account_setup(screenshot: Path) -> None:
    def account_fields_visible() -> bool:
        screenshot.unlink(missing_ok=True)
        subprocess.run(["scrot", screenshot], check=True, timeout=10)
        screenshot.chmod(0o644)
        result = subprocess.run(["tesseract", screenshot, "stdout", "--psm", "11"],
                                check=True, capture_output=True, text=True, timeout=10)
        labels = " ".join(result.stdout.lower().split())
        return "full name" in labels and "email address" in labels

    wait_for(account_fields_visible, 60)
    print("The rendered account form shows the full name and email address fields.", flush=True)


def exercise_pairing_tools(profile: Path) -> None:
    def book(config: Path, address: str) -> Path:
        path = config / "volparossa/mail/address-book.json"
        path.parent.mkdir(mode=0o700, parents=True)
        path.write_text(json.dumps({"version": 1, "address": address, "contacts": []}))
        return path

    ambient = Path.home() / ".config"
    ordinary = book(ambient, "ordinary@example.test")
    original = ordinary.read_bytes()
    environment = dict(os.environ, XDG_CONFIG_HOME=str(ambient))
    with tempfile.TemporaryDirectory() as work:
        alternate = Path(work) / "alternate"
        alternate.mkdir(mode=0o700)
        refused = subprocess.run([LAUNCHER, "--profile", alternate, "--paired", "contacts", "list"],
                                 capture_output=True, timeout=15, env=environment)
        assert refused.returncode != 0 and not any(alternate.iterdir())
        subprocess.run([LAUNCHER, "--profile", alternate, "--prepare-only"],
                       check=True, capture_output=True, timeout=20, env=environment)
        for selected, address in ((profile, "default@example.test"), (alternate, "alternate@example.test")):
            enrollment, = selected.parent.glob(".volparossa-mail-*")
            book(enrollment / "config", address)
            options = [] if selected == profile else ["--profile", str(selected)]
            listing = subprocess.check_output([LAUNCHER, *options, "--paired", "contacts", "list"],
                                              timeout=15, env=environment)
            assert json.loads(listing) == {"address": address, "contacts": []}
        bundle = Path(work) / "owner.bundle"
        signal_profile = Path(work) / "signal"
        signal_profile.mkdir(mode=0o700)
        init = subprocess.check_output(
            [LAUNCHER, "--paired", "signal", "init", "--profile", signal_profile, "--bundle", bundle],
            timeout=30, env=environment,
        )
        assert json.loads(init)["bundle_sha256"] == hashlib.sha256(bundle.read_bytes()).hexdigest()
    assert ordinary.read_bytes() == original
    print("Paired tools share the selected desktop address book and private Signal runtime.", flush=True)


def exercise(profile: Path) -> None:
    with zipfile.ZipFile(XPI) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["browser_specific_settings"]["gecko"]["id"] == ADDON
    assert not profile.exists()
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        ["gio", "launch", DESKTOP_ENTRY], stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=errors, start_new_session=True,
    ) as app:
        try:
            assert app.wait(timeout=10) == 0, "GIO could not launch the installed desktop entry"
            print("Waiting for the packaged Thunderbird window on its default profile.", flush=True)
            window = wait_for(lambda: visible_window(app.pid), 50)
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
            assert visible_window(app.pid) is not None
            print(f"Paired add-on active, version {manifest['version']}, XPI SHA-256 "
                  f"{hashlib.sha256(installed.read_bytes()).hexdigest()}.", flush=True)
            verify_registration(profile)
            capture_account_setup(Path("/evidence/first-launch.png"))
            exercise_pairing_tools(profile)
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
    exercise(Path.home() / ".local/share/volparossa-mail/profile")
    print("PASS packaged Mail first launch on isolated Debian 13 amd64.", flush=True)
