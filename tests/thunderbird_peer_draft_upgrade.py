# SPDX-License-Identifier: GPL-3.0-only
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

from public_ai_thunderbird import PREFERENCES, ROOT, stage_thunderbird
from smoke_thunderbird_stalwart import port_open, retire
from thunderbird_import_ui import Display, Marionette, wait_for
from thunderbird_peer_draft_guest import ADDON, CREATE, PANE, close_review
from thunderbird_peer_draft_selection import check_selection
from thunderbird_peer_draft_visual import OLD_REVIEW, RETAINED_REVIEW, fixtures, open_review, review_state, seed

HOST = "org.volparossa.peer_mail"
NEW_VERSION = "0.1.5"


@contextmanager
def launch(args, env):
    child = subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
    try:
        yield child
    finally:
        assert retire(child)


def register(bundle: Path, node: Path, env: dict, manifest: Path) -> None:
    subprocess.run(["python3", "-B", bundle / "scripts/peer_draft_install.py", "register", "--node", node],
                   env=env, stdout=subprocess.DEVNULL, check=True, timeout=10)
    data = json.loads(manifest.read_text())
    assert data["name"] == HOST and data["allowed_extensions"] == [ADDON]
    assert data["path"] == str(bundle / "integration/peer-mail/thunderbird-host.py")
    assert manifest.with_suffix(".node").resolve(strict=True) == node


def review_install(work: Path, env: dict, bundle: Path, version: str, expected: str,
                   draft: tuple[Path, str, str], uri: str | None = None) -> str:
    path, subject, message_id = draft
    with launch(["dbus-run-session", "--", work / "thunderbird/thunderbird", "--no-remote",
                 "--profile", work / "profile", "--marionette", "--remote-allow-system-access"], env) as client:
        wait_for(lambda: port_open(2828), 35)
        with socket.create_connection(("127.0.0.1", 2828), timeout=20) as port, port.makefile("rwb") as stream:
            driver = Marionette(stream)
            capabilities = driver.command("WebDriver:NewSession", capabilities={"alwaysMatch": {}})["capabilities"]
            assert capabilities["browserVersion"] == "157.0" and capabilities["moz:buildID"] == "20260928193122"
            driver.command("Marionette:SetContext", value="chrome")
            assert driver.command("Addon:Install", path=str(bundle / "volparossa-peer-draft.xpi"),
                                  temporary=False) == ADDON
            wait_for(lambda: driver.chrome(PANE + "return !!pane?.folderPane"))
            if uri is None:
                display = Display()
                try:
                    if driver.chrome("return document.elementFromPoint(850,20)?.tagName.toLowerCase()==='account-hub-container'"):
                        display.click(938, 206)
                finally:
                    display.x.XCloseDisplay(display.display)
                uri = driver.chrome(CREATE, str(path))
            if version == NEW_VERSION:
                check_selection(driver, *draft, expected, uri=uri, clear_on_open=False)
            else:
                open_review(driver, uri, message_id)
            def reached():
                state = review_state(driver)
                return state if state is not None and state["status"] == expected else None
            result = wait_for(reached)
            assert result["subject"] == subject and not result["disabled"], result
            assert driver.page("return (window.wrappedJSObject?.browser || globalThis.browser).runtime.getManifest().version") == version
            button = "Check private delivery" if version == NEW_VERSION else "Send privately"
            assert driver.page('return document.getElementById("send").textContent') == button
            close_review(driver)
            driver.command("Marionette:Quit", flags=["eAttemptQuit"])
        assert client.wait(timeout=25) == 0 and not port_open(2828)
    return uri


def trial(args) -> dict:
    assert os.geteuid() != 0 and socket.if_nameindex() == [(1, "lo")]
    os.umask(0o077)
    old, new, node = (path.resolve(strict=True) for path in (args.before, args.after, args.node))
    pins = json.loads((ROOT / "third_party/thunderbird-extension-smoke.json").read_bytes())["runtime_inputs"]
    with tempfile.TemporaryDirectory(prefix="vp-mail-upgrade-", dir="/tmp") as tmp:
        work = Path(tmp)
        stage_thunderbird(args.archive, work, pins)
        home, profile, runtime = (work / name for name in ("home", "profile", "runtime"))
        for path in (home, profile, runtime):
            path.mkdir(mode=0o700)
        env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
                   XDG_RUNTIME_DIR=str(runtime), DISPLAY=":143", MOZ_CRASHREPORTER_DISABLE="1")
        os.environ["DISPLAY"] = env["DISPLAY"]
        prefs = PREFERENCES | {"mailnews.mark_message_read.auto": False}
        (profile / "user.js").write_text("".join(f"user_pref({json.dumps(k)}, {json.dumps(v)});\n"
                                                 for k, v in prefs.items()))
        draft = fixtures(work)["retained"]
        seed(home, draft[0].read_bytes())
        owner = home / ".config/volparossa/mail"
        book = owner / "address-book.json"
        data = json.loads(book.read_text())
        previous_profile = old / "local-owner-data"
        previous_profile.mkdir(mode=0o700)
        data["contacts"][0]["profile"] = str(previous_profile)
        book.write_text(json.dumps(data))
        retained = owner / "selected-mail.sqlite"
        journal = previous_profile / "journal-marker"
        journal.write_bytes(b"synthetic mail state in the original package directory")
        private_before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (book, retained, journal)}
        manifest = home / ".mozilla/native-messaging-hosts" / (HOST + ".json")
        register(old, node, env, manifest)
        registered_before = manifest.read_bytes()
        backup = Path(tempfile.mkdtemp(prefix="paired-registration-", dir=manifest.parent)) / manifest.name
        unrelated = manifest.with_name("unrelated.json")
        unrelated.write_bytes(b"synthetic unrelated registration")
        with launch(["/usr/bin/Xvfb", ":143", "-screen", "0", "1280x960x24", "-nolisten", "tcp"], env):
            wait_for(lambda: Path("/tmp/.X11-unix/X143").exists())
            print("Checking original package", flush=True, file=sys.stderr)
            uri = review_install(work, env, old, "0.1.2", OLD_REVIEW, draft)
            manifest.rename(backup)
            register(new, node, env, manifest)
            assert backup.read_bytes() == registered_before
            print("Checking upgraded package with existing draft", flush=True, file=sys.stderr)
            assert review_install(work, env, new, NEW_VERSION, RETAINED_REVIEW, draft, uri) == uri
            manifest.rename(backup.with_name("candidate.json"))
            backup.rename(manifest)
            assert manifest.read_bytes() == registered_before
            print("Checking rollback in the same profile", flush=True, file=sys.stderr)
            assert review_install(work, env, old, "0.1.2", OLD_REVIEW, draft, uri) == uri
        assert private_before == {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in private_before}
        assert unrelated.read_bytes() == b"synthetic unrelated registration"
        assert manifest.with_suffix(".node").resolve(strict=True) == node
    assert not work.exists()
    return {"passed": True, "old_version": "0.1.2", "new_version": NEW_VERSION, "rolled_back_to": "0.1.2",
            "same_profile_and_draft": True, "paired_registration_restored": True, "state_bytes_preserved": True,
            "existing_selection_recognized": True, "unrelated_registration_preserved": True,
            "native_node_binding_preserved": True, "profile_removed": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Exercise the paired Mail upgrade and rollback in an isolated profile.")
    for arg in ("archive", "before", "after", "node"):
        parser.add_argument("--" + arg, required=True, type=Path)
    print(json.dumps(trial(parser.parse_args()), sort_keys=True))
