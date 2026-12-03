#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only

from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
from zipfile import ZipFile

from debian_first_launch_gui import ADDON, PACKAGE, XPI, active_addon, verify_registration
import smoke_stalwart as server
from smoke_thunderbird_stalwart import mailbox, port_open, retire
import stalwart_owner_smtp as receiver
from thunderbird_composed_draft import SMTP_BODY, SMTP_SUBJECT, send_in_composer
from thunderbird_import_ui import Display, Marionette, wait_for
import thunderbird_owner_inbox as reader

PRIVATE = Path("/opt/work/private")
CREATE_SENDER = """
const {MailServices} = ChromeUtils.importESModule("resource:///modules/MailServices.sys.mjs");
const account = MailServices.accounts.createAccount();
const incoming = MailServices.accounts.createIncomingServer("sender", "127.0.0.1", "pop3");
const identity = MailServices.accounts.createIdentity();
identity.email = "sender@example.test";
identity.fullName = "Synthetic Sender";
account.incomingServer = incoming;
account.addIdentity(identity);
incoming.valid = true;
document.querySelector("account-hub-container")?.modal?.close();
"""


@contextmanager
def client(selection, log):
    command = [selection.binary, "--no-remote", "--profile", selection.profile,
               "--marionette", "--remote-allow-system-access"]
    with subprocess.Popen(command, env=selection.environment(), stdin=subprocess.DEVNULL,
                          stdout=log, stderr=subprocess.STDOUT, start_new_session=True) as process:
        try:
            wait_for(lambda: port_open(2828) or process.poll() is not None, 45)
            assert process.poll() is None
            assert Path(f"/proc/{process.pid}/exe").resolve() in {
                selection.binary, selection.binary.with_name("thunderbird-bin"),
            }
            yield
            assert process.wait(timeout=30) == 0
        finally:
            assert retire(process) and not port_open(2828), "Mail did not stop cleanly"


def send(selection, owner, log):
    with client(selection, log), socket.create_connection(("127.0.0.1", 2828), timeout=15) as conn:
        with conn.makefile("rwb") as stream:
            driver = Marionette(stream)
            capability = driver.command(
                "WebDriver:NewSession",
                capabilities={"alwaysMatch": {"unhandledPromptBehavior": "ignore"}},
            )["capabilities"]
            assert (capability["browserVersion"], capability["moz:buildID"]) == ("157.0", "20260928193122")
            driver.command("Marionette:SetContext", value="chrome")
            wait_for(lambda: driver.chrome(reader.PANE + "return !!pane?.folderPane"), 25)
            driver.chrome(CREATE_SENDER)
            screen = Display()
            try:
                send_in_composer(driver, screen, ADDON, receiver.SMTP_PORT, owner)
            finally:
                screen.x.XCloseDisplay(screen.display)
            driver.command("Marionette:Quit", flags=["eAttemptQuit"])


def delivered_message(owner, password, account):
    def inbox_ids():
        result = server.call(owner, password, "Email/query", {"accountId": account, "limit": 3})
        assert result["accountId"] == account
        return result["ids"]

    ids = wait_for(inbox_ids, 30)
    assert len(ids) == 1
    raw = receiver.inbox_mime(owner, password, account, ids[0])
    parsed = BytesParser(policy=policy.default).parsebytes(raw)
    assert parsed["From"].addresses[0].addr_spec == "sender@example.test"
    assert parsed["To"].addresses[0].addr_spec == owner
    assert parsed["Subject"] == SMTP_SUBJECT
    assert parsed.get_body().get_content().strip() == SMTP_BODY
    message_id = str(parsed["Message-ID"])
    assert message_id.startswith("<") and message_id.endswith(">") and len(message_id) > 2
    return message_id[1:-1], len(raw), hashlib.sha256(raw).hexdigest()


def exercise(log, processes, progress):
    sys.path.insert(0, str(PACKAGE / "app/scripts"))
    from mail_first_launch import default_profile, plan

    progress["phase"] = "install-owned-profile"
    subprocess.run(["/usr/bin/volparossa-mail", "--prepare-only"], check=True, timeout=30)
    profile = default_profile()
    selection = plan(profile, PACKAGE / "app", Path(os.environ["XDG_RUNTIME_DIR"]))
    verify_registration(profile)
    profile_stat = profile.stat()
    admin, password = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    server.write_json(PRIVATE / "store.json", {"@type": "Sqlite", "path": str(PRIVATE / "store.sqlite"),
                                              "poolWorkers": 2, "poolMaxConnections": 4})
    environment = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TMPDIR": "/tmp",
                   "STALWART_HOSTNAME": "mail.volparossa.test"}
    progress["phase"] = "mailbox-start"
    recovery = environment | {"STALWART_RECOVERY_MODE": "1", "STALWART_RECOVERY_ADMIN": "fixture-admin:" + admin}
    original = server.start_server(recovery, log, admin, processes)
    owner, account, _ = mailbox(admin, password, progress, smtp=True, inbox=True)
    receiver.configure(admin)
    ca = reader.configure(admin, PRIVATE)
    assert retire(original)
    processes.remove(original)
    server.start_server(environment | {"STALWART_PUBLIC_URL": "http://127.0.0.1:8080"},
                        log, password, processes, username=owner)
    reader.verify_imap_certificate(ca)
    reader.trust_imap_ca(profile, ca)
    progress["phase"] = "send-native-smtp"
    send(selection, owner, log)
    with XPI.open("rb") as package_xpi:
        xpi_sha256 = hashlib.file_digest(package_xpi, "sha256").hexdigest()
    with ZipFile(XPI) as archive:
        version = json.loads(archive.read("manifest.json"))["version"]
    assert active_addon(profile, version)
    progress["phase"] = "verify-smtp-delivery"
    message_id, size, digest = delivered_message(owner, password, account)
    progress["phase"] = "reopen-native-imap"
    with client(selection, log):
        received = reader.read(owner, password, progress, subject=SMTP_SUBJECT, body=SMTP_BODY, message_id=message_id)
    assert received["implicit_tls"] and received["untrusted_certificate_rejected"]
    assert received["subject_displayed"] and received["message_body_displayed"]
    assert os.path.samestat(profile_stat, profile.stat()) and active_addon(profile, version)
    return {"smtp_messages_delivered": 1, "same_message_opened_over_imap_tls": True,
            "untrusted_certificate_rejected": True, "message_bytes": size, "message_sha256": digest,
            "same_package_profile_after_reopen": True, "paired_addon_version": version, "paired_addon_sha256": xpi_sha256}


if __name__ == "__main__":
    assert os.getuid() != 0 and socket.if_nameindex() == [(1, "lo")]
    os.umask(0o077)
    processes = []
    progress = {"phase": "isolation"}
    try:
        PRIVATE.mkdir(mode=0o700)
        with tempfile.TemporaryFile(dir=PRIVATE) as log:
            receipt = exercise(log, processes, progress)
    except Exception:
        print(json.dumps(progress), file=sys.stderr, flush=True)
        raise
    finally:
        assert all([retire(process) for process in reversed(processes)]), "Stalwart did not stop cleanly"
    print(json.dumps(receipt | {"process_groups_joined": True}, sort_keys=True))
