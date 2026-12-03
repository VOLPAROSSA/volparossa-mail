# SPDX-License-Identifier: GPL-3.0-only
"""Select a real local Thunderbird draft and verify the resulting offline peer deposit."""

import argparse
import contextlib
from email import policy
from email.parser import BytesParser
import json
import os
import secrets
import shutil
from pathlib import Path
import socket
import sqlite3
import subprocess
import tempfile
import zipfile

from peer_mail_guest import (
    ACCEPT,
    CORE,
    MESSAGE,
    NODE,
    ROOT,
    SIGNAL,
    command,
    core,
    digest,
    offline_providers,
    open_in_thunderbird,
    owner_server,
)
import owner_service_guest as mailbox
from stalwart_owner_smtp import SMTP_PORT, inbox_mime
from smoke_stalwart import MAIL, call
from thunderbird_owner_inbox import issue_test_certificate
from smoke_thunderbird_stalwart import PREFERENCES, port_open, retire
from thunderbird_import_ui import CENTER, Display, Marionette, wait_for
from thunderbird_owner_inbox import PANE
from thunderbird_composed_draft import SMTP_BODY, SMTP_SUBJECT, save_in_composer, send_in_composer

ADDON = "volparossa-peer-draft@volparossa.local"
ATTACHMENT = bytes.fromhex("000102030405feff")
SENDER_PREFERENCES = PREFERENCES | {
    "mailnews.mark_message_read.auto": False,
    "mail.provider.suppress_dialog_on_startup": True,
}
PAIRED_REVIEW = "The recipient is paired. Send this saved version, including its attachments, into private custody."
UNPAIRED_REVIEW = "This draft has no matching paired sender and recipient. You can choose ordinary mail in Thunderbird."
RETAINED_REVIEW = "You already chose to send this saved draft privately. Check or resume the original delivery."
ORIGINAL_REVIEW = "The paired recipient will receive this saved version, including its attachments."
UPGRADE_SUBJECT = "Saved draft across upgrade"
UPGRADE_MESSAGE_ID = "mail-upgrade@example.test"
PREVIOUS_PACKAGE = Path("/opt/previous-paired-mail")
PREVIOUS_XPI = PREVIOUS_PACKAGE / "volparossa-peer-draft.xpi"
CURRENT_XPI = Path("/opt/peer-draft.xpi")
RECOVERY_XPI = Path("/opt/synthetic-recovery.xpi")
MANAGED_POLICY = Path("/opt/thunderbird/distribution/policies.json")
CREATE = """
const {MailServices} = ChromeUtils.importESModule("resource:///modules/MailServices.sys.mjs");
let local;
try { local = MailServices.accounts.localFoldersServer; } catch { /* not created yet */ }
if (!local) MailServices.accounts.createLocalMailAccount();
const root = MailServices.accounts.localFoldersServer.rootFolder;
const folder = root.containsChildNamed("Drafts") ? root.getChildNamed("Drafts")
  : root.QueryInterface(Ci.nsIMsgLocalMailFolder).createLocalSubfolder("Drafts");
folder.setFlag(Ci.nsMsgFolderFlags.Drafts);
const file = Cc["@mozilla.org/file/local;1"].createInstance(Ci.nsIFile);
file.initWithPath(arguments[0]);
return new Promise((resolve,reject) => MailServices.copy.copyFileMessage(file,folder,null,true,
  Ci.nsMsgMessageFlags.Read,"",{
    onStartCopy(){},onProgress(){},setMessageKey(){},getMessageId(){return null;},
    onStopCopy(status){if (Components.isSuccessCode(status)) resolve(folder.URI); else reject(status);}
  },null));
"""


def pair(work, providers):
    profiles = [work / "sender", work / "recipient"]
    bundles = [work / "sender.bundle", work / "recipient.bundle"]
    keys = []
    for device, profile, bundle in zip(providers, profiles, bundles):
        keys.append(
            command(
                [
                    CORE,
                    "--control-socket",
                    device["socket"],
                    "content",
                    "recipient-key",
                    "--identity",
                    device["identity"],
                    "--passphrase-file",
                    device["passphrase"],
                ]
            )["identity_public_key_hex"]
        )
        command([NODE, SIGNAL, "init", "--profile", profile, "--bundle", bundle])
    addresses = ("sender@example.test", "owner@volparossa.test")
    owners = (Path(os.environ["HOME"]) / ".config/volparossa/mail", work / "recipient-contacts")
    for side, peer in ((0, 1), (1, 0)):
        fingerprint = digest(bundles[peer].read_bytes())
        paired = command([
            "/usr/bin/python3", "-I", "-B", ROOT / "integration/peer-mail/contacts.py", "pair",
            "--owner", owners[side], "--from", addresses[side], "--address", addresses[peer],
            "--profile", profiles[side], "--peer-bundle", bundles[peer], "--trusted-bundle-sha256", fingerprint,
            "--core-owner-key", keys[peer], "--invitation", providers[side]["sendInvitation"],
            "--core-config", work / "providers" / ("a", "b")[side] / "core.json", "--node", NODE,
        ])
        assert paired == {"status":"paired", "address":addresses[peer], "core_owner_key":keys[peer],
                          "peer_bundle_sha256":fingerprint}
    return profiles[1]


@contextlib.contextmanager
def launched(args, *, stderr=subprocess.DEVNULL):
    child = subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=stderr,
        start_new_session=True,
    )
    try:
        yield child
    finally:
        assert retire(child), "test process did not retire"


def manager_active(manager):
    assert manager.poll() is None
    try:
        status = subprocess.check_output(["xprop", "-root", "_NET_SUPPORTING_WM_CHECK"], timeout=3)
    except subprocess.TimeoutExpired:
        return False
    return b"window id # 0x" in status


@contextlib.contextmanager
def sender_ui(profile, *, manage_windows=False):
    os.environ.update(HOME=str(profile.parent / "home"), XDG_RUNTIME_DIR=str(profile.parent / "runtime"))
    with contextlib.ExitStack() as session:
        session.enter_context(launched(["/opt/Xvfb", ":143", "-screen", "0", "1280x960x24", "-nolisten", "tcp"]))
        wait_for(lambda: Path("/tmp/.X11-unix/X143").exists())
        if manage_windows:
            manager = session.enter_context(launched(["/usr/bin/openbox", "--sm-disable"]))
            wait_for(lambda: manager_active(manager))
        with launched(["dbus-run-session", "--", "/opt/thunderbird/thunderbird", "--no-remote",
                       "--profile", str(profile), "--marionette", "--remote-allow-system-access"]) as client:
            wait_for(lambda: port_open(2828), 30)
            with socket.create_connection(("127.0.0.1", 2828), timeout=15) as sock, sock.makefile("rwb") as stream:
                driver = Marionette(stream)
                caps = driver.command(
                    "WebDriver:NewSession",
                    capabilities={"alwaysMatch": {"unhandledPromptBehavior": "ignore"}},
                )["capabilities"]
                assert caps["browserVersion"] == "157.0" and caps["moz:buildID"] == "20260928193122"
                screen = Display()
                try:
                    yield driver, screen
                finally:
                    screen.x.XCloseDisplay(screen.display)
                driver.command("Marionette:Quit", flags=["eAttemptQuit"])
            assert client.wait(timeout=30) == 0


def install_paired_extension(driver):
    driver.command("Marionette:SetContext", value="chrome")
    wait_for(lambda: driver.chrome(PANE + "return !!pane?.folderPane"))
    user_manifests = Path(
        driver.chrome('return Services.dirsvc.get("XREUserNativeManifests",Ci.nsIFile).path')
    )
    assert user_manifests.is_relative_to(Path(os.environ["HOME"]))
    registered = subprocess.check_output(
        ["/usr/bin/python3", "-B", ROOT / "scripts/peer_draft_install.py", "register", "--node", NODE], text=True
    ).strip()
    assert Path(registered) == user_manifests / "native-messaging-hosts/org.volparossa.peer_mail.json"
    assert Path(registered).with_suffix(".node").resolve(strict=True) == Path(NODE)
    assert shutil.which("node") != NODE
    assert driver.command("Addon:Install", path="/opt/peer-draft.xpi", temporary=False) == ADDON
    return str(user_manifests.relative_to(Path(os.environ["HOME"])))


def review_unpaired_draft(driver, screen, uri, work):
    unpaired_address = "unpaired@example.test"
    unpaired = work / "unpaired.eml"
    unpaired.write_bytes(MESSAGE.replace(b"Private peer acceptance", b"Unpaired review")
        .replace(b"peer-test@example.test", b"unpaired-draft@example.test")
        .replace(b"owner@volparossa.test", unpaired_address.encode()))
    assert driver.chrome(CREATE, str(unpaired)) == uri
    review(driver, screen, uri, "Unpaired review", "unpaired-draft@example.test",
           after=UNPAIRED_REVIEW, recipient=unpaired_address, send_enabled=False)
    close_review(driver)


def click_draft(driver, screen, source, compose):
    directory = install_paired_extension(driver)
    if compose:
        uri, original = save_in_composer(driver, screen, source, prefer_paired=True)
    else:
        uri, original = driver.chrome(CREATE, str(source)), MESSAGE
    message_id = str(BytesParser(policy=policy.default).parsebytes(original)["Message-ID"]).strip("<>")
    if compose:
        review_unpaired_draft(driver, screen, uri, source.parent)
        # Native Filelink drafts can hold owner-side provider parameters on a MIME part.
        placeholder = source.parent / "filelink.eml"
        placeholder.write_bytes(MESSAGE.replace(b"Private peer acceptance", b"Filelink review")
            .replace(b"peer-test@example.test", b"filelink@example.test")
            .replace(b"Content-Transfer-Encoding:", b"X-Mozilla-Cloud-Part: cloudFile; url=https://example.invalid/file;\r\n"
                     b" provider=synthetic-local-account\r\nContent-Transfer-Encoding:"))
        reject_draft(driver, screen, uri, placeholder, "Filelink review", "filelink@example.test",
                     "Attach the original file in Thunderbird, save the draft, and select it again.", during_review=True)
        # The raw correspondence fits exactly; Signal framing must also fit the Core limit.
        large = source.parent / "large.eml"
        header = (b"From: sender@example.test\r\nTo: owner@volparossa.test\r\nSubject: Size review\r\n"
                  b"Message-ID: <size@example.test>\r\nContent-Type: text/plain\r\n\r\n")
        count, last = divmod(4 * 1024 * 1024 - len(header) - 2, 80)
        large.write_bytes(header + (b"a" * 78 + b"\r\n") * count + b"b" * last + b"\r\n")
        assert large.stat().st_size == 4 * 1024 * 1024
        reject_draft(driver, screen, uri, large, "Size review", "size@example.test",
                     "The encrypted message exceeds 4 MiB. Reduce the message or its attachments and save the draft again.")
    review(driver, screen, uri, "Private peer acceptance", message_id)
    return directory, original, message_id, uri


def wait_for_custody(driver, home, work):
    states = {
        PAIRED_REVIEW: "preview",
        "Requesting custody from both providers…": "requested",
        "Both providers have the message for the recipient.": "confirmed",
        "The local mail service did not confirm custody. Check the service and retry this draft.": "native-connection",
        "Custody is unconfirmed. Retry this same saved draft to check the original delivery.": "sender-unconfirmed",
        UNPAIRED_REVIEW: "unpaired",
    }

    def state():
        text = driver.page('return document.querySelector("#status").textContent')
        return states.get(text, "other")

    try:
        wait_for(lambda: state() == "confirmed", 45)
    except TimeoutError:
        # Allowlisted observations only. A failure report never contains a message, account, grant, or path.
        selector = home / ".config/volparossa/mail/selected-mail.sqlite"
        result = {"ui": state(), "selector_opened": selector.exists(), "selection_rows": 0,
                  "signal_envelopes": 0, "provider_receipt": False}
        if selector.is_file():
            with sqlite3.connect(selector.as_uri() + "?mode=ro", uri=True) as db:
                result["selection_rows"] = db.execute("SELECT count(*) FROM selections").fetchone()[0]
                result["provider_receipt"] = bool(db.execute("SELECT count(*) FROM selections WHERE result IS NOT NULL").fetchone()[0])
        with sqlite3.connect((work / "sender/signal-mail.sqlite").as_uri() + "?mode=ro", uri=True) as db:
            result["signal_envelopes"] = db.execute("SELECT count(*) FROM outgoing").fetchone()[0]
        console = driver.chrome("""
            const messages = Services.console.getMessageArray().map(item => item.message || "");
            return ["No such native application", "Native messaging proxy/portal is not available", "Permission denied",
                    "Failed to start", "disconnected port", "not executable"].filter(
                      needle => messages.some(message => message.includes(needle)));
        """)
        result["native_diagnostics"] = console
        raise RuntimeError("Draft delivery stopped: " + json.dumps(result, sort_keys=True)) from None


def reject_draft(driver, screen, uri, source, subject, message_id, explanation, *, during_review=False):
    assert driver.chrome(CREATE, str(source)) == uri
    review(driver, screen, uri, subject, message_id,
           after=explanation if during_review else PAIRED_REVIEW, send_enabled=not during_review)
    if not during_review:
        screen.click(*driver.page(CENTER, "#send"))
        wait_for(lambda: driver.page('return document.querySelector("#status").textContent') == explanation, 35)
    close_review(driver)


def close_review(driver):
    driver.chrome('const t=document.getElementById("tabmail"); t.closeTab(t.currentTabInfo);')
    wait_for(lambda: driver.chrome(PANE + "return !!pane?.folderPane"))


def review(driver, screen, uri, subject, message_id, *, after=PAIRED_REVIEW,
           recipient="owner@volparossa.test", send_enabled=True, review_parameter="review"):
    hub_is_open = driver.chrome('return !!document.querySelector("account-hub-container")?.modal?.open')
    assert not hub_is_open, "account setup blocks Mail toolbar"
    driver.chrome(PANE + "pane.displayFolder(arguments[0])", uri)
    coords = wait_for(
        lambda: driver.chrome(
            PANE
            + """
      const s = [...pane.document.querySelectorAll("#threadTree .subject, #threadTree .subject-line")]
        .find(e => e.textContent.trim()===arguments[0]);
      if (!s) return null;
      const r=s.getBoundingClientRect();
      return r.width && [(pane.mozInnerScreenX+r.x+r.width/2)*pane.devicePixelRatio,
                         (pane.mozInnerScreenY+r.y+r.height/2)*pane.devicePixelRatio];
    """, subject
        ),
        30,
    )
    screen.click(*coords)
    wait_for(
        lambda: driver.chrome(
            PANE + 'return pane.gDBView?.hdrForFirstSelectedMessage?.messageId===arguments[0]', message_id
        )
    )
    screen.click(*driver.chrome(CENTER, f"button[extension='{ADDON}']"))
    wait_for(
        lambda: driver.chrome(
            "return document.getElementById('tabmail')?.currentTabInfo?.browser?"
            ".currentURI.spec.startsWith('moz-extension:')"
        )
    )
    assert driver.page("return document.title") == "Send to a paired contact"
    wait_for(lambda: driver.page('return document.querySelector("#status").textContent') == after)
    assert driver.page('return !!new URL(location.href).searchParams.get(arguments[0])', review_parameter)
    assert driver.page('return !document.querySelector("#send").disabled') == send_enabled
    assert recipient in driver.page('return document.querySelector("#to").textContent')
    assert driver.page('return document.querySelector("#subject").textContent') == subject


def ordinary_smtp(profile, user, password, account, inbox):
    def message_ids():
        response = call(user, password, "Email/query", {"accountId": account, "limit": 3,
                                                       "filter": {"inMailbox": inbox}})
        ids = response["ids"]
        assert response["accountId"] == account and len(ids) == len(set(ids))
        return set(ids)

    before = message_ids()
    assert len(before) == 1

    def delivered():
        current = message_ids()
        return current if current != before else None

    with sender_ui(profile, manage_windows=True) as (driver, screen):
        driver.command("Marionette:SetContext", value="chrome")
        send_in_composer(driver, screen, ADDON, SMTP_PORT, user, ordinary_override=True)
    after = wait_for(delivered, 25)
    assert len(after) == 2 and before < after
    (email_id,) = after - before
    raw = inbox_mime(user, password, account, email_id)
    parsed = BytesParser(policy=policy.default).parsebytes(raw)
    assert parsed["From"].addresses[0].addr_spec == "sender@example.test"
    assert parsed["To"].addresses[0].addr_spec == user
    assert parsed["Subject"] == SMTP_SUBJECT and parsed["Message-ID"]
    assert parsed.get_body().get_content().strip() == SMTP_BODY
    return {"received_with_installed_paired_addon": True, "allowed_ordinary_once": True,
            "message_bytes": len(raw), "message_sha256": digest(raw)}


def receive_in_inbox(work, recipient_profile, invitation, core_message_id, fetched, original, message_id,
                     sender_profile):
    """Open the one UI-selected message in the other owner’s fresh Thunderbird profile."""
    home = work / "recipient-ui"
    home.mkdir(mode=0o700)
    ca, cert, key = issue_test_certificate(home)
    user, password = "owner@volparossa.test", secrets.token_urlsafe(32)
    subprocess.run(
        [
            "/usr/bin/python3",
            "-B",
            mailbox.LIB / "initialize-owner.py",
            user,
            "--imap-cert",
            cert,
            "--imap-key",
            key,
        ],
        input=password.encode(),
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=100,
    )
    key.unlink()
    with owner_server(user, password) as account:
        boxes = call(user, password, "Mailbox/get", {"accountId": account, "properties": ["id", "role"]})
        (inbox,) = [box["id"] for box in boxes["list"] if box["role"] == "inbox"]
        dest = home / "connection.json"
        dest.write_text(
            json.dumps(
                {
                    "server": "http://127.0.0.1:8080",
                    "username": user,
                    "accountId": account,
                    "mailboxId": inbox,
                    "coreConfig": str(work / "providers/b/core.json"),
                }
            )
        )
        journal = home / "journal"
        journal.mkdir(mode=0o700)
        result = command(
            [
                "/usr/bin/python3",
                "-B",
                ACCEPT,
                "--profile",
                recipient_profile,
                "--invitation",
                invitation,
                "--connection",
                dest,
                "--state-dir",
                journal,
                "--node",
                NODE,
                "--core",
                CORE,
            ],
            password=password.encode(),
        )
        assert result["imported"] == 1 and result["pending"] == 0
        assert result["fetch_complete"] and result["listed_providers"] == 2 and not result["degraded"]
        record = json.loads((journal / "pickup/receipts" / (core_message_id + ".json")).read_bytes())
        receipt = record["delivery"]
        assert receipt["message_id"] == core_message_id and len(record["confirmation"]["acknowledgement_receipts"]) == 2
        assert receipt["message_sha256"] == digest(original) and receipt["acknowledged_providers"] == 2
        assert fetched("after-import")["messages_fetched"] == 0
        displayed = open_in_thunderbird(home, ca, user, password, message_id)
        ordinary = ordinary_smtp(sender_profile, user, password, account, inbox) if sender_profile else None
        return displayed, ordinary


def prepare_sender_profile(work):
    home, profile, runtime = (work / name for name in ("home", "profile", "runtime"))
    for d in (home, profile, runtime):
        d.mkdir(mode=0o700)
    # Some desktops have a different system Node. Even an unusable one first
    # on PATH must not replace the executable selected during registration.
    wrong_node = runtime / "node"
    wrong_node.write_text("#!/bin/sh\nexit 91\n")
    wrong_node.chmod(0o700)
    os.environ.update(
        HOME=str(home),
        XDG_RUNTIME_DIR=str(runtime),
        DISPLAY=":143",
        MOZ_CRASHREPORTER_DISABLE="1",
        PATH=f"{runtime}:/usr/bin:/bin",
    )
    Path("/tmp/.X11-unix").mkdir(mode=0o1777, exist_ok=True)
    (profile / "user.js").write_text(
        "".join(f"user_pref({json.dumps(k)}, {json.dumps(v)});\n" for k, v in SENDER_PREFERENCES.items())
    )
    return home, profile


def review_upgraded_draft(driver, screen, uri, version, previous=False):
    review(driver, screen, uri, UPGRADE_SUBJECT, UPGRADE_MESSAGE_ID,
           after=ORIGINAL_REVIEW if previous else PAIRED_REVIEW,
           review_parameter="tab" if previous else "review")
    assert driver.page("return (window.wrappedJSObject?.browser || globalThis.browser).runtime.getManifest().version") == version
    close_review(driver)


def load_upgrade_addon(driver, path):
    driver.command("Marionette:SetContext", value="chrome")
    wait_for(lambda: driver.chrome(PANE + "return !!pane?.folderPane"))
    assert driver.command("Addon:Install", path=str(path), temporary=False) == ADDON


def addon_version(path):
    with zipfile.ZipFile(path) as xpi:
        return json.loads(xpi.read("manifest.json"))["version"]


def set_managed_bundle(xpi):
    settings = {"installation_mode": "normal_installed", "install_url": xpi.as_uri(), "updates_disabled": True}
    candidate = MANAGED_POLICY.with_suffix(".tmp")
    candidate.write_text(json.dumps({"policies": {"ExtensionSettings": {ADDON: settings}}}))
    candidate.replace(MANAGED_POLICY)


def verify_managed_bundle(driver, profile, xpi, version):
    driver.command("Marionette:SetContext", value="chrome")
    wait_for(lambda: driver.chrome(PANE + "return !!pane?.folderPane"))
    assert driver.chrome("""
        const settings = Services.policies.getExtensionSettings(arguments[0]);
        return settings?.installation_mode === "normal_installed"
            && (settings.install_url?.spec ?? settings.install_url) === arguments[1]
            && settings.updates_disabled === true;
    """, ADDON, xpi.as_uri())
    wait_for(lambda: driver.chrome("""
        const {AddonManager} = ChromeUtils.importESModule("resource://gre/modules/AddonManager.sys.mjs");
        return AddonManager.getAddonByID(arguments[0]).then(addon =>
            addon?.isActive && addon.version === arguments[1]);
    """, ADDON, version), 25)
    installed = (profile / "extensions" / (ADDON + ".xpi")).read_bytes()
    assert installed == xpi.read_bytes()
    return digest(installed)


def upgrade_draft_fixture(work):
    draft = work / "upgrade.eml"
    draft.write_bytes(MESSAGE.replace(b"Private peer acceptance", UPGRADE_SUBJECT.encode())
                      .replace(b"peer-test@example.test", UPGRADE_MESSAGE_ID.encode()))
    return draft


def original_upgrade_draft(work, profile):
    draft = upgrade_draft_fixture(work)
    with sender_ui(profile, manage_windows=True) as (driver, screen):
        load_upgrade_addon(driver, PREVIOUS_XPI)
        uri = driver.chrome(CREATE, str(draft))
        review_upgraded_draft(driver, screen, uri, "0.1.2", previous=True)
    return uri


def prepare_review_profile(work):
    home, profile = prepare_sender_profile(work)
    owner = home / ".config/volparossa/mail"
    pairing = owner / "test-peer"
    pairing.mkdir(mode=0o700, parents=True)
    (owner / "address-book.json").write_text(json.dumps({
        "version": 1,
        "address": "sender@example.test",
        "contacts": [{
            "address": "owner@volparossa.test",
            "profile": str(pairing),
            "peer_bundle_sha256": "a" * 64,
            "core_owner_key": "b" * 64,
            "invitation_hex": "00",
            "core": {field: str(owner / field) for field in ("executable", "socket", "identity", "passphrase")},
        }],
    }))
    return home, profile, owner


def verify_competing_thunderbird_start(profile):
    from mail_managed_install import idle_profile

    args = ["dbus-run-session", "--", "/opt/thunderbird/thunderbird", "--headless",
            "--no-remote", "--profile", str(profile)]
    with idle_profile(profile) as verify_profile_lock:
        with launched(args, stderr=subprocess.PIPE) as contender:
            _, stderr = contender.communicate(timeout=20)
            assert contender.returncode == 0, (contender.returncode, stderr[-1500:])
            assert b"Thunderbird is already running, but is not responding." in stderr, stderr[-1500:]
        verify_profile_lock()


def verify_other_profile_cannot_report_health(work, profile, installed, version):
    other = work / "other-profile"
    other.mkdir(mode=0o700)
    shutil.copyfile(profile / "user.js", other / "user.js")
    with sender_ui(other, manage_windows=True) as (driver, screen):
        verify_managed_bundle(driver, other, installed, version)
        screen.click(*wait_for(lambda: driver.chrome(CENTER, f"button[extension='{ADDON}']")))
        wait_for(lambda: driver.chrome(
            "return document.getElementById('tabmail')?.currentTabInfo?.browser?"
            ".currentURI.spec.startsWith('moz-extension:')"
        ))
        wait_for(lambda: driver.page("return !!(window.wrappedJSObject?.browser || globalThis.browser)?.runtime"))
        reply = driver.page("""
            const runtime = (window.wrappedJSObject?.browser || globalThis.browser).runtime;
            return runtime.sendNativeMessage("org.volparossa.peer_mail", {
              version: 1, operation: "check_managed_health", addon_version: runtime.getManifest().version,
            });
        """)
        assert reply == {"status": "unconfirmed"}, reply


def wait_managed_health(store, status_check, expected):
    health = store / "current/health.json"
    release = json.loads((store / "current/release.json").read_bytes())
    installed_sha = digest((store / "current/package" / PREVIOUS_XPI.name).read_bytes())
    try:
        wait_for(lambda: health.exists() and json.loads(health.read_bytes())["result"] == expected, 30)
    except TimeoutError:
        status = json.loads(subprocess.check_output(status_check, timeout=10))
        raise AssertionError(f"expected startup health {expected}, observed {status['state']}") from None
    status = json.loads(subprocess.check_output(status_check, timeout=10))
    assert status["state"] == f"health_check_{expected}"
    assert status["release_sha256"] == release["sha256"] and status["xpi_sha256"] == installed_sha


def signed_recovery_trial(work, update, uri):
    profile, store = work / "profile", work / "managed-mail"
    current, health = store / "current/package", store / "current/health.json"
    installed = current / PREVIOUS_XPI.name
    status_check = [update[0], "-I", "-B", ROOT / "scripts/mail_managed_install.py", "--root", store, "--status"]
    good_protocol = (current / "integration/signal-mail/protocol.mjs").read_bytes()

    def offer(name):
        command = list(update)
        command[command.index("--feed") + 1] = Path("/opt/managed-mail-feed/offers") / name
        return subprocess.run(command, capture_output=True, timeout=35)

    def select_offer(name, sequence):
        selected = offer(name)
        assert selected.returncode == 0, selected.stderr.decode(errors="replace")[-1500:]
        release = json.loads(selected.stdout)
        assert release["state"] == "selected" and release["sequence"] == sequence
        assert not health.exists()
        return release

    def verify_startup(expected):
        version = addon_version(installed)
        installed_sha = digest(installed.read_bytes())
        with sender_ui(profile, manage_windows=True) as (driver, screen):
            assert verify_managed_bundle(driver, profile, installed, version) == installed_sha
            wait_managed_health(store, status_check, expected)
            review_upgraded_draft(driver, screen, uri, version)
        return version, installed_sha

    failed_release = select_offer("faulty", 2)
    failed_version, failed_xpi_sha = verify_startup("failed")
    assert (current / "integration/signal-mail/protocol.mjs").read_bytes() == (
        good_protocol + b"\nthrow new Error('synthetic runtime fault');\n"
    )
    failed_record = (store / "current/release.json").read_bytes()
    failed_health = health.read_bytes()

    def refused_offer(name, reason):
        refused = offer(name)
        assert refused.returncode == 1 and refused.stderr.strip() == (
            "Mail update refused: " + reason
        ).encode(), refused.stderr.decode(errors="replace")[-1500:]
        assert (store / "current/release.json").read_bytes() == failed_record
        assert health.read_bytes() == failed_health
        assert digest(installed.read_bytes()) == failed_xpi_sha

    refused_offer("normal", "the selected Mail release has not passed its health check")
    refused_offer("wrong-recovery", "the signed recovery does not match the selected Mail release")
    pause = store / "paused"
    pause.touch(mode=0o600)
    try:
        refused_offer("recovery", "managed Mail activation is paused")
        paused = json.loads(subprocess.check_output(status_check, timeout=10))
        assert paused["state"] == "health_check_failed" and paused["paused"] is True
    finally:
        pause.unlink()
    recovery_release = select_offer("recovery", 5)
    assert recovery_release["recovery_for"] == failed_release["sha256"]
    assert (current / "integration/signal-mail/protocol.mjs").read_bytes() == good_protocol
    pending = offer("successor")
    assert pending.returncode == 1 and pending.stderr.strip() == (
        b"Mail update refused: the selected Mail release has not passed its health check"
    ), pending.stderr.decode(errors="replace")[-1500:]
    assert json.loads(subprocess.check_output(status_check, timeout=10))["release_sha256"] == recovery_release["sha256"]
    recovery_version, recovery_xpi_sha = verify_startup("passed")
    retained = store / f"previous-for-{recovery_release['sha256']}"
    assert (retained / "release.json").read_bytes() == failed_record
    assert (retained / "health.json").read_bytes() == failed_health
    assert digest((retained / "package" / PREVIOUS_XPI.name).read_bytes()) == failed_xpi_sha
    successor_release = select_offer("successor", 6)
    assert "recovery_for" not in successor_release
    successor_version, successor_xpi_sha = verify_startup("passed")
    return {
        "faulty_package_failed_startup": True,
        "ordinary_update_refused_when_failed": True, "wrong_recovery_refused": True,
        "paused_recovery_resumed": True, "pending_recovery_blocks_ordinary_update": True,
        "recovery_installed_and_healthy": True, "successor_installed_and_healthy": True,
        "failed_release_sha256": failed_release["sha256"], "failed_xpi_sha256": failed_xpi_sha,
        "failed_version": failed_version,
        "recovery_release_sha256": recovery_release["sha256"], "recovery_for": recovery_release["recovery_for"],
        "recovery_xpi_sha256": recovery_xpi_sha, "recovery_version": recovery_version,
        "successor_release_sha256": successor_release["sha256"], "successor_xpi_sha256": successor_xpi_sha,
        "successor_version": successor_version,
    }


def managed_selection(work, update_python, core_revision, *, signed_recovery=False):
    from mail_managed_install import SIGNAL_MODULE

    home, profile, owner = prepare_review_profile(work)
    store = work / "managed-mail"
    store.mkdir(mode=0o700)
    (store / "current").mkdir(mode=0o700)
    current = store / "current/package"
    shutil.copytree(PREVIOUS_PACKAGE, current)
    current.chmod(0o700)
    shutil.copytree(ROOT / "integration/signal-mail/node_modules", store / "node_modules", symlinks=True)
    installed = current / PREVIOUS_XPI.name
    before_xpi = installed.read_bytes()
    before_host = (current / "integration/peer-mail/thunderbird-host.py").read_bytes()
    before_contacts = (owner / "address-book.json").read_bytes()
    set_managed_bundle(installed)
    before_policy = MANAGED_POLICY.read_bytes()
    subprocess.run(["/usr/bin/python3", "-B", current / "scripts/peer_draft_install.py",
                    "register", "--node", NODE], check=True, stdout=subprocess.DEVNULL, timeout=10)
    manifest = home / ".mozilla/native-messaging-hosts/org.volparossa.peer_mail.json"
    before_registration = manifest.read_bytes()
    before_node = manifest.with_suffix(".node").readlink()
    subprocess.run([update_python, "-I", "-B", ROOT / "scripts/mail_managed_install.py",
                    "--root", store, "--profile", profile, "--policy", MANAGED_POLICY],
                   check=True, stdout=subprocess.DEVNULL, timeout=15)
    status_check = [update_python, "-I", "-B", ROOT / "scripts/mail_managed_install.py", "--root", store, "--status"]
    assert json.loads(subprocess.check_output(status_check, timeout=10)) == {"state": "enrolled", "paused": False}
    authority = Path("/opt/managed-mail-feed")
    update = [update_python, "-I", "-B", ROOT / "scripts/mail_update.py",
              "--trusted-root", authority / "root.json", "--feed", authority / "feed",
              "--state", work / "update", "--core-revision", core_revision,
              "--min-sequence", "1", "--managed-root", store]
    original = upgrade_draft_fixture(work)
    with sender_ui(profile, manage_windows=True) as (driver, screen):
        verify_managed_bundle(driver, profile, installed, "0.1.2")
        uri = driver.chrome(CREATE, str(original))
        review_upgraded_draft(driver, screen, uri, "0.1.2", previous=True)
        refused = subprocess.run(update, capture_output=True, timeout=35)
        assert refused.returncode == 1 and refused.stderr.strip() in {
            b"Mail update refused: the managed Thunderbird profile has an existing lock",
            b"Mail update refused: the managed Thunderbird profile is still open",
        }, "managed selection must refuse the running native Thunderbird profile"
        assert installed.read_bytes() == before_xpi
    verify_competing_thunderbird_start(profile)
    selected = subprocess.run(update, capture_output=True, timeout=35)
    assert selected.returncode == 0, selected.stderr.decode(errors="replace").strip()[-1500:]
    release = json.loads(selected.stdout)
    assert release["state"] == "selected" and release["package"] == str(current)
    assert release["managed_protocol"] == 1 and release["core_revision"] == core_revision
    assert installed.read_bytes() == CURRENT_XPI.read_bytes()
    assert json.loads(subprocess.check_output(status_check, timeout=10))["state"] == "selected"
    health = store / "current/health.json"

    with sender_ui(profile, manage_windows=True) as (driver, screen):
        version = addon_version(installed)
        installed_sha = verify_managed_bundle(driver, profile, installed, version)
        wait_managed_health(store, status_check, "passed")
        review_upgraded_draft(driver, screen, uri, version)
    last_health = health.read_bytes()
    verify_other_profile_cannot_report_health(work, profile, installed, version)
    assert health.read_bytes() == last_health
    module = store / SIGNAL_MODULE
    unavailable = module.with_suffix(".withheld")
    module.rename(unavailable)
    try:
        with sender_ui(profile) as (driver, _):
            verify_managed_bundle(driver, profile, installed, version)
            wait_managed_health(store, status_check, "failed")
    finally:
        unavailable.rename(module)
    with sender_ui(profile, manage_windows=True) as (driver, screen):
        verify_managed_bundle(driver, profile, installed, version)
        wait_managed_health(store, status_check, "passed")
        review_upgraded_draft(driver, screen, uri, version)
    primary_release, primary_xpi_sha, primary_version = release, installed_sha, version
    recovery_receipt = signed_recovery_trial(work, update, uri) if signed_recovery else None
    previous = store / f"previous-for-{primary_release['sha256']}" / "package"
    assert (previous / PREVIOUS_XPI.name).read_bytes() == before_xpi
    assert (previous / "integration/peer-mail/thunderbird-host.py").read_bytes() == before_host
    assert manifest.read_bytes() == before_registration and manifest.with_suffix(".node").readlink() == before_node
    assert MANAGED_POLICY.read_bytes() == before_policy and (owner / "address-book.json").read_bytes() == before_contacts
    return {"running_profile_refused": True, "competing_start_refused_with_lock_intact": True,
            "stable_policy_installed_selected_xpi": True,
            "observed_startup_health_failure_and_recheck": True,
            "other_profile_health_refused": True,
            "preserved_draft_and_previous_package": True, "release_sha256": primary_release["sha256"],
            "policy_installed_xpi_sha256": primary_xpi_sha, "selected_version": primary_version,
            "signed_recovery": recovery_receipt}


def compose_review(work, upgrade=False, managed_upgrade=False):
    home, profile, owner = prepare_review_profile(work)
    attachment = work / "attachment.bin"
    attachment.write_bytes(ATTACHMENT)
    if upgrade:
        subprocess.run(["/usr/bin/python3", "-B", PREVIOUS_PACKAGE / "scripts/peer_draft_install.py",
                        "register", "--node", NODE], check=True, stdout=subprocess.DEVNULL, timeout=10)
        manifests = home / ".mozilla/native-messaging-hosts"
        manifest = manifests / "org.volparossa.peer_mail.json"
        runtime = manifest.with_suffix(".node")
        unrelated = manifests / "other.json"
        unrelated.write_bytes(b"synthetic unrelated registration")
        original_binding = runtime.readlink()
        original_manifest = manifest.read_bytes()
        private_before = (owner / "address-book.json").read_bytes()
        upgrade_uri = original_upgrade_draft(work, profile)
        installer = ["/usr/bin/python3", "-B", ROOT / "scripts/peer_draft_install.py"]
        backup = manifests / "upgrade-recovery.json"
        subprocess.run(installer + ["upgrade-host", "--from-package", PREVIOUS_PACKAGE, "--backup", backup],
                       check=True, stdout=subprocess.DEVNULL, timeout=10)
        assert json.loads(manifest.read_bytes())["path"] == str(ROOT / "integration/peer-mail/thunderbird-host.py")
        assert runtime.readlink() == original_binding
        if managed_upgrade:
            set_managed_bundle(CURRENT_XPI)
    with sender_ui(profile, manage_windows=True) as (driver, screen):
        if upgrade:
            version = addon_version(CURRENT_XPI)
            assert version != "0.1.2"
            if managed_upgrade:
                installed_xpi_sha = verify_managed_bundle(driver, profile, CURRENT_XPI, version)
            else:
                load_upgrade_addon(driver, CURRENT_XPI)
            review_upgraded_draft(driver, screen, upgrade_uri, version)
        else:
            install_paired_extension(driver)
        uri, _ = save_in_composer(driver, screen, attachment, prefer_paired=True)
        review_unpaired_draft(driver, screen, uri, work)
    receipt = {"saved_local_review": True, "returned_to_main_review": True, "unpaired_send_disabled": True,
               "send_opened_preferred_review": True}
    if upgrade:
        subprocess.run(installer + ["restore-host", "--backup", backup],
                       check=True, stdout=subprocess.DEVNULL, timeout=10)
        recovered_version = "0.1.2"
        if managed_upgrade:
            recovered_version = addon_version(RECOVERY_XPI)
            set_managed_bundle(RECOVERY_XPI)
        with sender_ui(profile, manage_windows=True) as (driver, screen):
            if managed_upgrade:
                verify_managed_bundle(driver, profile, RECOVERY_XPI, recovered_version)
                assert driver.chrome("return Services.vc.compare(arguments[0], arguments[1]) > 0;",
                                     recovered_version, version)
            else:
                load_upgrade_addon(driver, PREVIOUS_XPI)
            review_upgraded_draft(driver, screen, upgrade_uri, recovered_version, previous=True)
        assert manifest.read_bytes() == original_manifest and runtime.readlink() == original_binding
        assert unrelated.read_bytes() == b"synthetic unrelated registration"
        assert (owner / "address-book.json").read_bytes() == private_before
        if managed_upgrade:
            receipt.update(
                policy_installed_exact_xpi=True, policy_installed_xpi_sha256=installed_xpi_sha,
                higher_version_recovery_preserved_draft=True,
            )
        else:
            receipt["upgrade_and_rollback_preserved_draft"] = True
    return receipt


def trial(work, compose):
    home, profile = prepare_sender_profile(work)
    source = work / ("attachment.bin" if compose else "source.eml")
    source.write_bytes(ATTACHMENT if compose else MESSAGE)
    with offline_providers(work / "providers") as providers:
        recipient_profile = pair(work, providers)

        def fetch(name):
            return core(
                providers[1],
                "fetch",
                "--invitation",
                providers[1]["receiveInvitation"],
                "--output-dir",
                work / name,
            )

        with sender_ui(profile, manage_windows=compose) as (driver, screen):
            directory, original, message_id, uri = click_draft(driver, screen, source, compose)
            assert fetch("before-click")["messages_fetched"] == 0
            screen.click(*driver.page(CENTER, "#send"))
            wait_for_custody(driver, home, work)
            if compose:
                close_review(driver)
                review(driver, screen, uri, "Private peer acceptance", message_id, after=RETAINED_REVIEW)
                assert driver.page('return document.querySelector("#send").textContent') == "Check private delivery"
                screen.click(*driver.page(CENTER, "#send"))
                wait_for_custody(driver, home, work)
        report = fetch("peer")
        assert report["listed_providers"] == 2 and report["messages_fetched"] == 1
        (handoff,) = [d for d in (work / "peer").iterdir() if d.is_dir()]
        inbox, ordinary = receive_in_inbox(work, recipient_profile, providers[1]["receiveInvitation"], handoff.name,
                                           fetch, original, message_id, profile if compose else None)
        if ordinary is not None:
            assert fetch("after-ordinary-smtp")["messages_fetched"] == 0
            with contextlib.closing(sqlite3.connect((work / "sender/signal-mail.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
                assert db.execute("SELECT COUNT(*) FROM outgoing").fetchone() == (1,)
            ordinary["no_peer_delivery"] = True
        output = work / "opened.eml"
        opened = command(
            [
                NODE,
                SIGNAL,
                "open",
                "--profile",
                recipient_profile,
                "--input",
                handoff / "payload",
                "--output",
                output,
            ]
        )
        raw = output.read_bytes()
        assert opened["message_sha256"] == digest(raw) and raw == original
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        assert msg["Message-ID"] == f"<{message_id}>" and msg["Subject"] == "Private peer acceptance"
        parts = list(msg.iter_parts())
        assert "The recipient was offline." in parts[0].get_content()
        assert parts[1].get_payload(decode=True) == ATTACHMENT
    return {
        "thunderbird": "157.0",
        "native_host_root": directory,
        "used_registered_node": True,
        "edited_and_saved_in_composer": compose,
        "reviewed_saved_draft_from_compose_toolbar": compose,
        "send_opened_preferred_review": compose,
        "filelink_refused_before_custody": compose,
        "unpaired_recipient_refused_in_review": compose,
        "retained_delivery_confirmed_without_a_duplicate": compose,
        "oversize_encrypted_message_refused_before_custody": compose,
        "native_toolbar_and_send_clicked": True,
        "packaged_addon_installed": True,
        "owner_registered_both_contacts": True,
        "no_message_before_click": True,
        "offline_provider_count": 2,
        "receiver_inbox": inbox,
        "ordinary_smtp": ordinary,
        "receiver_picked_up_paired_invitation": True,
        "verified_import_acknowledgements": 2,
        "fetched_messages": 1,
        "message_bytes": len(raw),
        "message_sha256": digest(raw),
        "attachment_bytes_verified": 8,
        "local_store_headers_removed": True,
        "original_correspondence_bytes": True,
    }


if __name__ == "__main__":
    assert os.geteuid() != 0 and socket.if_nameindex() == [(1, "lo")]
    options = argparse.ArgumentParser()
    mode = options.add_mutually_exclusive_group()
    mode.add_argument("--compose", action="store_true")
    mode.add_argument("--compose-review", action="store_true")
    options.add_argument("--upgrade", action="store_true")
    options.add_argument("--managed-upgrade", action="store_true")
    options.add_argument("--managed-selector-python", type=Path)
    options.add_argument("--managed-core-revision")
    options.add_argument("--managed-recovery", action="store_true")
    args = options.parse_args()
    if args.upgrade and not args.compose_review:
        options.error("--upgrade requires --compose-review")
    if args.managed_upgrade and not args.upgrade:
        options.error("--managed-upgrade requires --upgrade")
    if args.managed_selector_python or args.managed_core_revision:
        if not (args.managed_selector_python and args.managed_core_revision and args.upgrade) or args.managed_upgrade:
            options.error("managed selection requires the isolated updater, Core revision and original package")
    if args.managed_recovery and not args.managed_selector_python:
        options.error("--managed-recovery requires managed selection")
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        work = Path(tmp)
        if args.managed_selector_python:
            receipt = managed_selection(work, args.managed_selector_python, args.managed_core_revision,
                                        signed_recovery=args.managed_recovery)
        elif args.compose_review:
            receipt = compose_review(work, args.upgrade, args.managed_upgrade)
        else:
            receipt = trial(work, args.compose)
    print(json.dumps(receipt, sort_keys=True))
