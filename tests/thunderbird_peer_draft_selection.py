# SPDX-License-Identifier: GPL-3.0-only
import argparse
import json
import os
from pathlib import Path
import socket
import sys
import tempfile

from public_ai_thunderbird import PREFERENCES, ROOT, stage_thunderbird
from smoke_thunderbird_stalwart import port_open
from thunderbird_import_ui import Display, Marionette, wait_for
from thunderbird_peer_draft_guest import ADDON, CREATE, PANE, PAIRED_REVIEW
from thunderbird_peer_draft_visual import fixtures, review_state, seed

SELECT_PROMPT = "Select one saved draft in the Drafts folder under Local Folders."


def check_selection(driver, path, subject, message_id, expected, *, uri=None, clear_on_open=True):
    if uri is None:
        uri = driver.chrome(CREATE, str(path))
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
    assert driver.page("""
        const [tab, message] = arguments;
        const api = window.wrappedJSObject?.browser || globalThis.browser;
        return api.mailTabs.setSelectedMessages(tab, [message]).then(async () => {
            const list = await api.mailTabs.getSelectedMessages(tab);
            return list.messages.map(item => item.id);
        });
    """, tab, message) == [message]
    assert driver.chrome("""
        const [addon, tab, messageId, clearOnOpen] = arguments;
        const {ExtensionParent} = ChromeUtils.importESModule("resource://gre/modules/ExtensionParent.sys.mjs");
        const extension = ExtensionParent.GlobalManager.getExtension(addon);
        const original = extension.tabManager.get(tab).nativeTab;
        const mail = document.getElementById("tabmail");
        const bootstrap = mail.currentTabInfo;
        mail.switchToTab(original);
        if (bootstrap !== original) mail.closeTab(bootstrap);
        const pane = mail.currentAbout3Pane;
        if (pane.gDBView.hdrForFirstSelectedMessage?.messageId !== messageId) return false;
        if (clearOnOpen) {
            const open = mail.openTab;
            mail.openTab = function(mode, ...options) {
                mail.openTab = open;
                pane.threadTree.selectedIndex = -1;
                pane.gDBView.selection?.clearSelection?.();
                return open.call(mail, mode, ...options);
            };
        }
        document.querySelector("button[extension='" + addon + "']").click();
        return true;
    """, ADDON, tab, message_id, clear_on_open)
    wait_for(lambda: driver.chrome("""
        const uri = document.getElementById("tabmail").currentTabInfo?.browser?.currentURI.spec;
        return uri?.startsWith("moz-extension:") && new URL(uri).search.length > 1;
    """))
    if clear_on_open:
        assert driver.page("""
            const api = window.wrappedJSObject?.browser || globalThis.browser;
            return api.mailTabs.getSelectedMessages(arguments[0]).then(list => list.messages.length);
        """, tab) == 0
    state = wait_for(lambda: result if (result := review_state(driver)) and result["status"] == expected else None)
    assert state["disabled"] == (expected == SELECT_PROMPT), state
    assert state["subject"] == ("" if expected == SELECT_PROMPT else subject), state


def run(work, bundle, node, arm):
    from thunderbird_peer_draft_upgrade import HOST, launch, register
    profile, runtime, home = (work / f"{arm}-{part}" for part in ("profile", "runtime", "home"))
    for path in (profile, runtime, home):
        path.mkdir(mode=0o700)
    env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
               XDG_RUNTIME_DIR=str(runtime), DISPLAY=":143", MOZ_CRASHREPORTER_DISABLE="1")
    (profile / "user.js").write_text("".join(f"user_pref({json.dumps(k)}, {json.dumps(v)});\n"
                                             for k, v in PREFERENCES.items()))
    drafts = fixtures(home)
    seed(home, drafts["retained"][0].read_bytes())
    register(bundle, node, env, home / ".mozilla/native-messaging-hosts" / (HOST + ".json"))
    with launch(["dbus-run-session", "--", work / "thunderbird/thunderbird", "--no-remote",
                 "--profile", profile, "--marionette", "--remote-allow-system-access"], env) as client:
        wait_for(lambda: port_open(2828), 35)
        with socket.create_connection(("127.0.0.1", 2828), timeout=20) as port, port.makefile("rwb") as stream:
            driver = Marionette(stream)
            cap = driver.command("WebDriver:NewSession", capabilities={"alwaysMatch": {}})["capabilities"]
            assert cap["browserVersion"] == "157.0" and cap["moz:buildID"] == "20260928193122"
            driver.command("Marionette:SetContext", value="chrome")
            assert driver.command("Addon:Install", path=str(bundle / "volparossa-peer-draft.xpi"),
                                  temporary=False) == ADDON
            wait_for(lambda: driver.chrome(PANE + "return !!pane?.folderPane"))
            display = Display()
            try:
                if driver.chrome("return document.elementFromPoint(850,20)?.tagName.toLowerCase()==='account-hub-container'"):
                    display.click(938, 206)
            finally:
                display.x.XCloseDisplay(display.display)
            check_selection(driver, *drafts["paired"], PAIRED_REVIEW if arm == "after" else SELECT_PROMPT)
            driver.command("Marionette:Quit", flags=["eAttemptQuit"])
        assert client.wait(timeout=25) == 0 and not port_open(2828)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Lose the native mail selection as Thunderbird opens the real review.")
    for param in ("archive", "before", "after", "node"):
        parser.add_argument("--" + param, type=Path, required=True)
    args = parser.parse_args()
    from thunderbird_peer_draft_upgrade import launch
    assert os.geteuid() != 0 and socket.if_nameindex() == [(1, "lo")]
    os.umask(0o077)
    os.environ["DISPLAY"] = ":143"
    old, new, node = (path.resolve(strict=True) for path in (args.before, args.after, args.node))
    pins = json.loads((ROOT / "third_party/thunderbird-extension-smoke.json").read_bytes())["runtime_inputs"]
    with tempfile.TemporaryDirectory(prefix="vp-mail-selection-", dir="/tmp") as directory:
        work = Path(directory)
        stage_thunderbird(args.archive, work, pins)
        with launch(["/usr/bin/Xvfb", ":143", "-screen", "0", "1280x960x24", "-nolisten", "tcp"], os.environ):
            wait_for(lambda: Path("/tmp/.X11-unix/X143").exists())
            print("Check prior behavior", flush=True, file=sys.stderr)
            run(work, old, node, "before")
            print("Check candidate behavior", flush=True, file=sys.stderr)
            run(work, new, node, "after")
    print(json.dumps({"passed": True, "old_review_lost_selection": True,
                      "new_review_kept_original_selection": True, "physical_delivery_trial_separate": True}))
