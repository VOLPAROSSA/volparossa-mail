# SPDX-License-Identifier: GPL-3.0-only
"""Exercise the installed Stalwart service with a fictional owner in its private network."""

import hashlib
import imaplib
import json
import os
from pathlib import Path
import pwd
import secrets
import smtplib
import socket
import ssl
import subprocess
import sys
import time
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import smoke_stalwart as server
import stalwart_owner_smtp as smtp
from smoke_stalwart import require
from owner_imaps import issue

STATE = Path("/var/lib/volparossa-mail")
LIB = Path("/usr/local/libexec/volparossa-mail")
OWNER = STATE / "trial-owner.json"


def wait_ready(user, password, process=None):
    deadline = time.monotonic() + 80
    while time.monotonic() < deadline:
        try:
            return server.http(user, password, "/jmap/session")
        except (ConnectionError, urllib.error.URLError):
            if process:
                require(process.poll() is None, "server exited before readiness")
            time.sleep(0.2)
    raise TimeoutError("JMAP did not become ready")


def bootstrap(packaged=False):
    require(not (STATE / "store.sqlite").exists() and not OWNER.exists(), "fresh test store required")
    owner, password = "owner@volparossa.test", secrets.token_urlsafe(32)
    command = (["/usr/bin/volparossa-mail-owner", "init", owner] if packaged
               else [sys.executable, "-B", LIB / "initialize-owner.py", owner])
    if packaged:
        account = pwd.getpwnam("volparossa-mail")
        certificate, key = issue(OWNER.parent, "local", "127.0.0.1")
        certificate.chmod(0o644)
        os.chown(key, account.pw_uid, account.pw_gid)
        command.extend(["--imap-cert", certificate, "--imap-key", key])
    supplied = (password + "\n").encode()
    first = subprocess.run(command, input=supplied, capture_output=True, timeout=100, check=True)
    require(first.stdout == b"Owner mailbox ready for the VOLPAROSSA Mail service.\n",
            "first-time setup did not confirm the new mailbox")
    require(packaged or not first.stderr, "legacy first-time setup reported a diagnostic")
    require(password.encode() not in first.stdout + first.stderr, "setup output contained the synthetic password")
    require({item.name for item in STATE.iterdir()} == {"store.sqlite"}, "unexpected published setup file")
    db = STATE / "store.sqlite"
    before = (db.stat().st_ino, hashlib.sha256(db.read_bytes()).digest())
    second = subprocess.run(command, input=(secrets.token_urlsafe(32) + "\n").encode(),
                            capture_output=True, timeout=10)
    require(second.returncode == 1 and b"already contains a mailbox" in second.stderr
            and (db.stat().st_ino, hashlib.sha256(db.read_bytes()).digest()) == before, "setup replaced an existing mailbox")
    server.write_json(OWNER, {"owner": owner, "password": password})
    if packaged:
        key.unlink()
        os.chown(OWNER, 0, account.pw_gid)
        OWNER.chmod(0o640)


def check_packaged_imap(owner, password):
    try:
        with imaplib.IMAP4_SSL("127.0.0.1", 2993, ssl_context=ssl.create_default_context(), timeout=8):
            raise ValueError("untrusted owner certificate accepted")
    except ssl.SSLCertVerificationError:
        pass
    context = ssl.create_default_context(cafile=str(OWNER.with_name("local.crt")))
    with imaplib.IMAP4_SSL("127.0.0.1", 2993, ssl_context=context, timeout=8) as client:
        client.authenticate("PLAIN", lambda _: b"\0" + owner.encode() + b"\0" + password.encode())
        require(client.select("INBOX", readonly=True) == ("OK", [b"1"]), "expected one IMAP Inbox item")
        result, parts = client.fetch("1", "(BODY.PEEK[])")
        require(result == "OK" and any(isinstance(part, tuple) and part[1].endswith(smtp.MESSAGE) for part in parts),
                "original MIME differed over IMAP TLS")


def observe(operation, packaged=False):
    details = json.loads(OWNER.read_bytes())
    owner, password = details["owner"], details["password"]
    session = wait_ready(owner, password)
    require(session["apiUrl"] == server.ORIGIN + "/jmap/" and
            session["uploadUrl"] == server.ORIGIN + "/jmap/upload/{accountId}/", "wrong local JMAP discovery origin")
    account = session["primaryAccounts"][server.MAIL]
    server.verify_owner(owner, password, account)
    if operation == "deliver":
        try:
            server.http(owner, secrets.token_urlsafe(32), "/jmap/session")
        except urllib.error.HTTPError as error:
            require(error.code == 401, "unexpected wrong-password response")
        else:
            raise ValueError("wrong password opened the mailbox")
        with smtplib.SMTP("127.0.0.1", smtp.SMTP_PORT, local_hostname="sender.example.test", timeout=15) as client:
            require(client.ehlo()[0] == 250 and client.mail("visitor@example.test")[0] == 250, "SMTP envelope")
            require(client.rcpt("unrelated@external.test")[0] == 550, "external recipient accepted")
            require(client.rcpt("absent@volparossa.test")[0] == 550, "unknown recipient accepted")
            require(client.rcpt(owner)[0] == 250 and client.data(smtp.MESSAGE)[0] == 250, "SMTP delivery refused")
    deadline = time.monotonic() + 30
    while True:
        ids = server.call(owner, password, "Email/query", {"accountId": account, "limit": 2})["ids"]
        if ids:
            break
        require(time.monotonic() < deadline, "Inbox remained empty")
        time.sleep(0.2)
    require(len(ids) == 1, "expected one delivered message")
    size, digest = smtp.inbox_message(owner, password, account, ids[0])
    db = (STATE / "store.sqlite").stat()
    receipt = {"email_id": ids[0], "received_bytes": size, "received_sha256": digest.hex(),
               "original_bytes": len(smtp.MESSAGE), "original_sha256": hashlib.sha256(smtp.MESSAGE).hexdigest(),
               "database_inode": db.st_ino, "database_device": db.st_dev}
    if packaged:
        check_packaged_imap(owner, password)
        receipt.update(imap_tls_same_message=True, untrusted_imap_certificate_rejected=True)
    print(json.dumps(receipt))


if __name__ == "__main__":
    mode, host_namespace = sys.argv[1:]
    packaged = Path(sys.argv[0]).resolve().parents[1] == Path("/run/volparossa-owner-mail-package-trial")
    if packaged:
        OWNER = Path("/run/volparossa-owner-mail-package-trial/trial-owner.json")
    os.umask(0o077)
    if mode == "package-bootstrap":
        require(packaged and os.geteuid() == 0 and os.readlink("/proc/self/ns/net") == host_namespace,
                "package bootstrap requires the host fixture")
        bootstrap(packaged=True)
    else:
        require(os.geteuid() != 0 and socket.if_nameindex() == [(1, "lo")]
                and os.readlink("/proc/self/ns/net") != host_namespace, "private loopback namespace required")
        if mode == "bootstrap":
            bootstrap()
        else:
            require(mode in ("deliver", "read"), "unknown operation")
            observe(mode, packaged=packaged)
