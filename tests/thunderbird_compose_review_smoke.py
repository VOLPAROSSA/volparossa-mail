# SPDX-License-Identifier: GPL-3.0-only

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from smoke_thunderbird_stalwart import PREFERENCES, port_open, retire, stage_thunderbird
from thunderbird_composed_draft import (COMPOSE, COMPOSE_WINDOW, FOLDER, REVIEW_WINDOW, SAVED_VERSION,
    allow_compose_review, click_compose_review, compose_review_page, save_in_composer, wait_compose_review)
from thunderbird_import_ui import Display, Marionette, wait_for
from thunderbird_peer_draft_guest import (CREATE, MESSAGE, PANE, SENDER_PREFERENCES,
    UNPAIRED_REVIEW, manager_active, review)

ADDON = "volparossa-peer-draft@volparossa.local"
PAIRED = "The recipient is paired. Send this saved version, including its attachments, into private custody."

SNAPSHOT = REVIEW_WINDOW + """
const [theme,height,compose] = arguments;
const g=compose ? Services.wm.getMostRecentWindow("msgcompose").browsingContext.currentWindowGlobal
                : review.document.getElementById("tabmail").currentTabInfo.browser.browsingContext.currentWindowGlobal;
const width=compose ? Services.wm.getMostRecentWindow("msgcompose").innerWidth : arguments[3];
return g.drawSnapshot(new DOMRect(0,0,width,height),1,theme==="dark"?"#1c1b22":"#ffffff").then(bitmap=>{
  const c=document.createElementNS("http://www.w3.org/1999/xhtml","canvas");
  c.width=width;c.height=height;c.getContext("2d").drawImage(bitmap,0,0);bitmap.close();
  return c.toDataURL("image/png");
});
"""


def emit(driver, output, label, theme, *, compose=False, width=0):
    data = driver.chrome(SNAPSHOT, theme, 280 if compose else 420, compose, width)
    assert data.startswith("data:image/png;base64,")
    png = base64.b64decode(data.split(",", 1)[1], validate=True)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    (output / (label + ".png")).write_bytes(png)
    return hashlib.sha256(png).hexdigest()


def browser(work, bundle, arm, theme, node, output, check_return):
    print(arm, theme, "profile", file=sys.stderr, flush=True)
    home, profile, runtime = (work / f"{arm}-{theme}-{name}" for name in ("home", "profile", "runtime"))
    for path in (home, profile, runtime):
        path.mkdir(mode=0o700)
    is_dark = theme == "dark"
    base_prefs = SENDER_PREFERENCES if check_return else PREFERENCES
    prefs = base_prefs | {"layout.css.prefers-color-scheme.content-override": int(not is_dark),
                          "ui.systemUsesDarkTheme": int(is_dark)}
    (profile / "user.js").write_text("".join(f"user_pref({json.dumps(k)}, {json.dumps(v)});\n"
                                             for k, v in prefs.items()))
    owner = home / ".config/volparossa/mail"
    (owner / "peer").mkdir(mode=0o700, parents=True)
    (owner / "address-book.json").write_text(json.dumps({
        "version": 1, "address": "sender@example.test", "contacts": [{
            "address": "owner@volparossa.test", "profile": str(owner / "peer"),
            "peer_bundle_sha256": "a" * 64, "core_owner_key": "b" * 64, "invitation_hex": "00",
            "core": {field: str(owner / field) for field in ("executable", "socket", "identity", "passphrase")},
        }],
    }))
    env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
               XDG_RUNTIME_DIR=str(runtime), DISPLAY=":143", MOZ_CRASHREPORTER_DISABLE="1")
    subprocess.run([sys.executable, "-B", bundle / "scripts/peer_draft_install.py", "register", "--node", node],
                   env=env, stdout=subprocess.DEVNULL, check=True, timeout=10)
    command = ["dbus-run-session", "--", work / "thunderbird/thunderbird", "--no-remote",
               "--profile", profile, "--marionette", "--remote-allow-system-access"]
    with subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          start_new_session=True) as client:
        try:
            wait_for(lambda: port_open(2828), 35)
            with socket.create_connection(("127.0.0.1", 2828), timeout=20) as port, port.makefile("rwb") as stream:
                driver = Marionette(stream)
                caps = driver.command("WebDriver:NewSession", capabilities={
                    "alwaysMatch": {"unhandledPromptBehavior": "ignore"}})["capabilities"]
                assert caps["browserVersion"] == "157.0" and caps["moz:buildID"] == "20260928193122"
                driver.command("Marionette:SetContext", value="chrome")
                assert driver.command("Addon:Install", path=str(bundle / "volparossa-peer-draft.xpi"),
                                      temporary=False) == ADDON
                screen = Display()
                try:
                    if driver.chrome("return document.elementFromPoint(850,20)?.tagName.toLowerCase()==='account-hub-container'"):
                        screen.click(938, 206)
                    result = observe_return(driver, screen, work) if check_return else observe(
                        driver, screen, work, arm, theme, output)
                finally:
                    screen.x.XCloseDisplay(screen.display)
                driver.chrome(COMPOSE_WINDOW + "if (w) { w.gContentChanged=false; w.close(); }")
                driver.command("Marionette:Quit", flags=["eAttemptQuit"])
            assert client.wait(timeout=25) == 0 and not port_open(2828)
            return result
        finally:
            assert retire(client)


def observe_return(driver, screen, work):
    wait_for(lambda: driver.chrome(PANE + "return !!pane?.folderPane"))
    uri, _ = save_in_composer(driver, screen, work / "attachment.bin")
    print("saved composition and closed the new review", file=sys.stderr, flush=True)
    address = "unpaired@example.test"
    unpaired = work / "unpaired.eml"
    unpaired.write_bytes(MESSAGE.replace(b"Private peer acceptance", b"Unpaired review")
                           .replace(b"peer-test@example.test", b"unpaired-draft@example.test")
                           .replace(b"owner@volparossa.test", address.encode()))
    assert driver.chrome(CREATE, str(unpaired)) == uri
    driver.chrome("""
        window.qaMainToolbarClicks=0;
        document.addEventListener("click", event=>{
            if (event.composedPath().some(node=>node.getAttribute?.("extension")===arguments[0])) {
                window.qaMainToolbarClicks++;
            }
        },true);
    """, ADDON)
    print(json.dumps(toolbar_state(driver, "before-review"), sort_keys=True), file=sys.stderr, flush=True)
    try:
        review(driver, screen, uri, "Unpaired review", "unpaired-draft@example.test",
               after=UNPAIRED_REVIEW, recipient=address, send_enabled=False)
    except TimeoutError:
        print(json.dumps(toolbar_state(driver, "after-click"), sort_keys=True), file=sys.stderr, flush=True)
        raise
    state = toolbar_state(driver, "review-opened")
    print(json.dumps(state, sort_keys=True), file=sys.stderr, flush=True)
    assert state["clicks"] == 1 and state["normalWindows"] == 1 and state["reviewOpen"]
    return {}


def toolbar_state(driver, phase):
    return driver.chrome("""
        const tab=document.getElementById("tabmail")?.currentTabInfo;
        const button=document.querySelector('button[extension="'+arguments[1]+'"]');
        const box=button?.getBoundingClientRect();
        const hit=box && document.elementFromPoint(box.x+box.width/2,box.y+box.height/2);
        return {phase:arguments[0],clicks:window.qaMainToolbarClicks,mainFocused:Services.focus.activeWindow===window,
            normalWindows:[...Services.wm.getEnumerator("mail:3pane")].length,
            reviewOpen:tab?.browser?.currentURI.scheme==="moz-extension",width:innerWidth,height:innerHeight,
            button:box && [box.x,box.y,box.width,box.height],hit:hit?.localName||null,
            toolbarHit:!!hit && hit.closest("button[extension]")===button};
    """, phase, ADDON)


def capture_review(driver, output, theme, mode):
    images = {}
    driver.chrome(REVIEW_WINDOW + "review.resizeTo(1520,890); review.moveTo(20,25);")
    for width in (390, 1440):
        driver.chrome(REVIEW_WINDOW + """
            const b=review.document.getElementById("tabmail").currentTabInfo.browser;
            for(const p of ["width","min-width","max-width"]) b.style.setProperty(p,arguments[0]+"px","important");
        """, width)
        wait_for(lambda: compose_review_page(driver, "return innerWidth") == width)
        expected = "Send privately" if mode == "saved" else "Allow compose access"
        assert compose_review_page(driver, """
            const send=document.getElementById("send");
            const note=document.getElementById("saved-version");
            return document.documentElement.scrollWidth===innerWidth && !send.disabled
                && send.textContent===arguments[0] && note.hidden===arguments[1]
                && send.getBoundingClientRect().bottom<420
                && matchMedia("(prefers-color-scheme: dark)").matches===arguments[2];
        """, expected, mode == "permission", theme == "dark")
        name = f"{mode}-review-{width}-{theme}-after"
        images[name] = emit(driver, output, name, theme, width=width)
    return images


def observe(driver, screen, work, arm, theme, output):
    driver.chrome(COMPOSE, str(work / "attachment.bin"))
    wait_for(lambda: driver.chrome(COMPOSE_WINDOW + 'return !!w?.document.getElementById("button-send")'))
    seen = driver.chrome(COMPOSE_WINDOW + 'return !!w.document.querySelector(\'[id$="-composeAction-toolbarbutton"]\')')
    if arm == "after" and not seen:
        seen = wait_for(lambda: driver.chrome(COMPOSE_WINDOW +
            'return !!w.document.querySelector(\'[id$="-composeAction-toolbarbutton"]\')'))
    assert seen == (arm == "after")
    result = {}
    for width in (740, 1280):
        driver.chrome(COMPOSE_WINDOW + "w.resizeTo(arguments[0],650);w.moveTo(20,25);", width)
        wait_for(lambda: driver.chrome(COMPOSE_WINDOW + "return w.outerWidth===arguments[0];", width))
        name = f"composer-{width}-{theme}-{arm}"
        result[name] = emit(driver, output, name, theme, compose=True)
    if arm == "before":
        return result

    print(arm, theme, "permission", file=sys.stderr, flush=True)
    try:
        allow_compose_review(driver, screen,
                             lambda: result.update(capture_review(driver, output, theme, "permission")))
    except TimeoutError:
        phase = driver.chrome(COMPOSE_WINDOW + REVIEW_WINDOW + """
            const n=review?.document.getElementById("addon-webext-permissions-notification");
            const t=review?.document.getElementById("tabmail")?.currentTabInfo?.browser?.currentURI.spec;
            const top=Services.focus.activeWindow;
            const messages=Services.console.getMessageArray().map(entry=>entry.message||"");
            const {ExtensionParent}=ChromeUtils.importESModule("resource://gre/modules/ExtensionParent.sys.mjs");
            const ext=ExtensionParent.GlobalManager.getExtension(arguments[0]);
            return {present:!!n, visible:!!n?.getBoundingClientRect().width, label:n?.getAttribute("buttonlabel")||"",
                route:t?.startsWith("moz-extension:") ? new URL(t).searchParams.get("compose") : null,
                composePermission:ext.hasPermission("compose"), focusedComposer:top===w, focusedMail:top===review,
                userGestureError:messages.some(msg=>/user gesture|user input handler/i.test(msg))};
        """, ADDON)
        print(json.dumps(phase, sort_keys=True), file=sys.stderr, flush=True)
        raise
    print(arm, theme, "save", file=sys.stderr, flush=True)
    screen.key("Control_L", True)
    screen.press("s")
    screen.key("Control_L", False)
    wait_for(lambda: driver.chrome(FOLDER + "return folder.getTotalMessages(false)===1"), 20)
    click_compose_review(driver, screen)
    wait_compose_review(driver)
    print(arm, theme, "review", file=sys.stderr, flush=True)
    wait_for(lambda: compose_review_page(driver, 'return document.getElementById("status").textContent') == PAIRED)
    assert compose_review_page(driver, 'return document.getElementById("saved-version").textContent') == SAVED_VERSION
    result.update(capture_review(driver, output, theme, "saved"))
    return result


def main(args):
    assert os.geteuid() and socket.if_nameindex() == [(1, "lo")]
    os.umask(0o077)
    pins = json.loads((ROOT / "third_party/thunderbird-extension-smoke.json").read_bytes())["runtime_inputs"]
    args.output.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(prefix="vp-compose-qa-", dir="/tmp") as tmp:
        work = Path(tmp)
        stage_thunderbird(args.archive, work, pins)
        (work / "attachment.bin").write_bytes(bytes(range(8)))
        os.environ["DISPLAY"] = ":143"
        display = "1280x960x24" if args.check_return else "1600x1000x24"
        with subprocess.Popen(["/usr/bin/Xvfb", ":143", "-screen", "0", display, "-nolisten", "tcp"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True) as x:
            try:
                wait_for(lambda: Path("/tmp/.X11-unix/X143").exists())
                with subprocess.Popen(["/usr/bin/openbox", "--sm-disable"], stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, start_new_session=True) as manager:
                    try:
                        wait_for(lambda: manager_active(manager))
                        hashes = {}
                        themes = ("light",) if args.check_return else ("light", "dark")
                        arms = (("after", args.after),) if args.check_return else (("before", args.before), ("after", args.after))
                        for theme in themes:
                            for arm, bundle in arms:
                                hashes.update(browser(work, bundle.resolve(), arm, theme, args.node.resolve(),
                                                      args.output, args.check_return))
                    finally:
                        assert retire(manager)
            finally:
                assert retire(x)
    assert not work.exists()
    print(json.dumps({"passed": True, "before_and_after": not args.check_return,
                      "returned_to_main_review": args.check_return, "saved_local_review": True,
                      "profiles_removed": True, "screenshots": hashes}, sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("archive", "before", "after", "node", "output"):
        parser.add_argument("--" + arg, required=True, type=Path)
    parser.add_argument("--check-return", action="store_true")
    main(parser.parse_args())
