# SPDX-License-Identifier: GPL-3.0-only
import argparse
import base64
from contextlib import ExitStack, closing
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import struct
import subprocess
import tempfile
import traceback

from public_ai_thunderbird import PREFERENCES, ROOT, stage_thunderbird
from thunderbird_import_ui import Display, Marionette, wait_for
from smoke_thunderbird_stalwart import port_open, retire
from thunderbird_peer_draft_guest import (
    ADDON, CREATE, MESSAGE, PANE, PAIRED_REVIEW, RETAINED_REVIEW, UNPAIRED_REVIEW, close_review,
)

OLD_REVIEW = "The paired recipient will receive this saved version, including its attachments."
FILELINK_REVIEW = "Attach the original file in Thunderbird, save the draft, and select it again."
UNAVAILABLE_REVIEW = "Could not check the selected draft. Check the local mail service and reopen this draft."
RECIPIENT = "owner@volparossa.test"
UNPAIRED = "unpaired@example.test"
WIDTHS = (390, 1440)
HEIGHT = 360
CASES = (
    ("paired", RECIPIENT, PAIRED_REVIEW, True),
    ("unpaired", UNPAIRED, UNPAIRED_REVIEW, False),
    ("retained", RECIPIENT, RETAINED_REVIEW, True),
    ("filelink", RECIPIENT, FILELINK_REVIEW, False),
    ("host-unavailable", RECIPIENT, UNAVAILABLE_REVIEW, False),
)


def seed(home: Path, retained: bytes) -> None:
    owner = home / ".config/volparossa/mail"
    owner.mkdir(mode=0o700, parents=True)
    profile = owner / "peer"
    profile.mkdir(mode=0o700)
    book = owner / "address-book.json"
    book.write_text(json.dumps({
        "version": 1, "address": "sender@example.test", "contacts": [
            {"address": RECIPIENT, "profile": str(profile), "peer_bundle_sha256": "a" * 64,
             "core_owner_key": "b" * 64, "invitation_hex": "00",
             "core": {field: str(owner / field) for field in ("executable", "socket", "identity", "passphrase")}}
        ],
    }))
    selection = hashlib.sha256(b"VOLPAROSSA Thunderbird saved draft v1\0" + retained).hexdigest()
    with closing(sqlite3.connect(owner / "selected-mail.sqlite")) as db, db:
        db.execute("CREATE TABLE selections (id TEXT PRIMARY KEY, digest TEXT)")
        db.execute("INSERT INTO selections VALUES (?, ?)", (selection, hashlib.sha256(retained).hexdigest()))


def fixtures(directory: Path) -> dict[str, tuple[Path, str, str]]:
    drafts = {}
    for name, recipient, _, _ in CASES:
        subject, message_id = f"Draft review - {name}", f"review-{name}@example.test"
        raw = (MESSAGE.replace(b"Private peer acceptance", subject.encode())
               .replace(b"peer-test@example.test", message_id.encode())
               .replace(RECIPIENT.encode(), recipient.encode()))
        if name == "filelink":
            raw = raw.replace(b"Content-Transfer-Encoding:", b"X-Mozilla-Cloud-Part: cloudFile;\r\n"
                              b" provider=synthetic-local-account\r\nContent-Transfer-Encoding:")
        path = directory / f"{name}.eml"
        path.write_bytes(raw)
        drafts[name] = (path, subject, message_id)
    return drafts


def open_review(driver: Marionette, uri: str, message_id: str) -> None:
    driver.chrome(PANE + "pane.displayFolder(arguments[0])", uri)
    tab, message = wait_for(lambda: driver.chrome(PANE + """
        const [uri, messageId, addon] = arguments;
        if (pane?.gFolder?.URI != uri) return null;
        const header = pane.gFolder.msgDatabase.getMsgHdrForMessageID(messageId);
        if (!header) return null;
        const {ExtensionParent} = ChromeUtils.importESModule("resource://gre/modules/ExtensionParent.sys.mjs");
        const extension = ExtensionParent.GlobalManager.getExtension(addon);
        const mail = document.getElementById("tabmail");
        const tab = extension.tabManager.getWrapper(mail.currentTabInfo).id;
        const message = extension.messageManager.convert(header).id;
        mail.openTab("contentTab", {url: extension.getURL("draft.html")});
        return [tab, message];
    """, uri, message_id, ADDON))
    wait_for(lambda: bool(review_state(driver)))
    selected = driver.page("""
        const [tab, message] = arguments;
        const api = window.wrappedJSObject?.browser || globalThis.browser;
        return api.mailTabs.setSelectedMessages(tab, [message]).then(async () => {
            const list = await api.mailTabs.getSelectedMessages(tab);
            const url = new URL(location.href);
            url.searchParams.set("tab", tab);
            window.setTimeout(() => location.replace(url.href), 50);
            return list.messages.map(item => item.id);
        });
    """, tab, message)
    assert selected == [message], selected


def review_state(driver: Marionette) -> dict | None:
    try:
        return driver.page("""
            const status = document.getElementById("status");
            return status ? {status: status.textContent, subject: document.getElementById("subject").textContent,
              to: document.getElementById("to").textContent, disabled: document.getElementById("send").disabled} : null;
        """)
    except ValueError as error:
        if str(error) != "marionette-command":
            raise
        return None


def capture(driver: Marionette, width: int, theme: str, output: Path) -> dict:
    driver.chrome("""
        const browser = document.getElementById("tabmail").currentTabInfo.browser;
        const width = arguments[0] + "px";
        for (const prop of ["width", "min-width", "max-width"]) {
          browser.style.setProperty(prop, width, "important");
        }
    """, width)
    wait_for(lambda: driver.page("return innerWidth") == width)
    layout = driver.page("""
        const status = document.getElementById("status");
        const send = document.getElementById("send");
        const box = send.getBoundingClientRect();
        return {width: innerWidth, height: innerHeight, dark: matchMedia("(prefers-color-scheme: dark)").matches,
          scrollWidth: document.documentElement.scrollWidth, buttonBottom: box.bottom, buttonLeft: box.left,
          buttonRight: box.right, background: getComputedStyle(document.documentElement).backgroundColor,
          status: status.textContent, button: send.textContent, disabled: send.disabled};
    """)
    assert layout["width"] == layout["scrollWidth"] == width and layout["dark"] == (theme == "dark"), layout
    assert 0 < layout["buttonBottom"] <= HEIGHT <= layout["height"]
    assert 0 <= layout["buttonLeft"] < layout["buttonRight"] <= width
    data = driver.chrome("""
        const [width, height, background] = arguments;
        const browser = document.getElementById("tabmail").currentTabInfo.browser;
        return browser.browsingContext.currentWindowGlobal.drawSnapshot(
          new DOMRect(0, 0, width, height), 1, background
        ).then(bitmap => {
          const canvas = document.createElementNS("http://www.w3.org/1999/xhtml", "canvas");
          canvas.width = width;
          canvas.height = height;
          canvas.getContext("2d").drawImage(bitmap, 0, 0);
          bitmap.close();
          return canvas.toDataURL("image/png");
        });
    """, width, HEIGHT, "#1c1b22" if theme == "dark" else "#ffffff")
    prefix = "data:image/png;base64,"
    assert data.startswith(prefix)
    image = base64.b64decode(data.removeprefix(prefix), validate=True)
    assert image[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", image[16:24]) == (width, HEIGHT)
    with output.open("xb") as stream:
        stream.write(image)
    return dict(layout, png_sha256=hashlib.sha256(image).hexdigest())


def browser(work: Path, bundle: Path, node: Path, theme: str, version: str, output: Path) -> dict:
    build = work / f"{version}-{theme}"
    build.mkdir(mode=0o700)
    home, profile, runtime = (build / name for name in ("home", "profile", "runtime"))
    for path in (home, profile, runtime):
        path.mkdir(mode=0o700)
    env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_RUNTIME_DIR=str(runtime),
               DISPLAY=":143", MOZ_CRASHREPORTER_DISABLE="1")
    subprocess.run(["python3", "-B", bundle / "scripts/peer_draft_install.py", "register", "--node", node],
                   env=env, stdout=subprocess.DEVNULL, check=True, timeout=10)
    dark = theme == "dark"
    prefs = PREFERENCES | {"ui.systemUsesDarkTheme": int(dark), "mailnews.mark_message_read.auto": False,
                           "layout.css.prefers-color-scheme.content-override": int(not dark),
                           "layout.css.devPixelsPerPx": "1.0"}
    (profile / "user.js").write_text("".join(f"user_pref({json.dumps(k)}, {json.dumps(v)});\n"
                                             for k, v in prefs.items()))
    drafts = fixtures(build)
    seed(home, drafts["retained"][0].read_bytes())
    with ExitStack() as cleanup:
        def launch(args: list[str | Path]) -> subprocess.Popen:
            child = subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True)
            def stop() -> None:
                assert retire(child)
            cleanup.callback(stop)
            return child

        executable = work / "thunderbird/thunderbird"
        client = launch(["dbus-run-session", "--", executable, "--no-remote", "--profile", profile,
                         "--marionette", "--remote-allow-system-access"])
        wait_for(lambda: port_open(2828), 35)
        with socket.create_connection(("127.0.0.1", 2828), timeout=20) as port, port.makefile("rwb") as stream:
            driver = Marionette(stream)
            capabilities = driver.command("WebDriver:NewSession", capabilities={"alwaysMatch": {}})["capabilities"]
            assert capabilities["browserVersion"] == "157.0" and capabilities["moz:buildID"] == "20260928193122"
            driver.command("Marionette:SetContext", value="chrome")
            assert driver.command("Addon:Install", path=str(bundle / "volparossa-peer-draft.xpi"),
                                  temporary=False) == ADDON
            display = Display()
            cleanup.callback(display.x.XCloseDisplay, display.display)
            wait_for(lambda: driver.chrome(PANE + "return !!pane?.folderPane"))
            if driver.chrome("return document.elementFromPoint(850,20)?.tagName.toLowerCase()==='account-hub-container'"):
                display.click(938, 206)
            observations = {}
            for name, recipient, status, enabled in CASES:
                print(f"{version}/{theme}/{name}", flush=True)
                path, subject, message_id = drafts[name]
                uri = driver.chrome(CREATE, str(path))
                if name == "host-unavailable":
                    (home / ".mozilla/native-messaging-hosts/org.volparossa.peer_mail.json").unlink()
                open_review(driver, uri, message_id)
                expected = OLD_REVIEW if version == "before" else status
                try:
                    state = wait_for(lambda: observed if (observed := review_state(driver))
                                     and observed["status"] == expected else None)
                except TimeoutError:
                    print("Synthetic review state:", review_state(driver), flush=True)
                    raise
                assert state["subject"] == subject and recipient in state["to"], state
                assert state["disabled"] == (version == "after" and not enabled), state
                driver.chrome("window.moveTo(0, 0); window.resizeTo(1500, 800);")
                for width in WIDTHS:
                    name_png = f"{name}-{width}-{theme}-{version}.png"
                    observations[name_png] = capture(driver, width, theme, output / name_png)
                close_review(driver)
            driver.command("Marionette:Quit", flags=["eAttemptQuit"])
        assert client.wait(timeout=25) == 0 and not port_open(2828)
    return observations


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare synthetic Thunderbird draft reviews from two packages.")
    for name in ("archive", "before", "after", "node", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    assert os.geteuid() != 0 and socket.if_nameindex() == [(1, "lo")]
    os.umask(0o077)
    pins = json.loads((ROOT / "third_party/thunderbird-extension-smoke.json").read_bytes())["runtime_inputs"]
    output = args.output.resolve()
    output.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(prefix="vp-review-", dir="/tmp") as tmp:
        work = Path(tmp)
        stage_thunderbird(args.archive, work, pins)
        xenv = dict(os.environ, DISPLAY=":143")
        x = subprocess.Popen(["/usr/bin/Xvfb", ":143", "-screen", "0", "1600x1000x24", "-nolisten", "tcp"],
                             env=xenv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            os.environ["DISPLAY"] = xenv["DISPLAY"]
            wait_for(lambda: Path("/tmp/.X11-unix/X143").exists())
            observations = {}
            failures = []
            for version, path in (("before", args.before), ("after", args.after)):
                for theme in ("light", "dark"):
                    try:
                        observations.update(browser(work, path.resolve(strict=True), args.node, theme, version, output))
                    except (AssertionError, OSError, ValueError):
                        failures.append(f"{version}/{theme}")
                        traceback.print_exc()
        finally:
            assert retire(x)
    if failures:
        raise SystemExit("Synthetic capture failed for " + ", ".join(failures))
    assert len(observations) == len(CASES) * len(WIDTHS) * 4
    (output / "observations.json").write_text(json.dumps(observations, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
