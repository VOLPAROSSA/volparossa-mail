# SPDX-License-Identifier: GPL-3.0-only

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shutil
import signal
import smtplib
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from typing import Final
import urllib.error

SOURCE: Final = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / "scripts"))
import smoke_stalwart as server
import stalwart_owner_smtp as mailbox
from smoke_thunderbird_stalwart import port_open
from thunderbird_owner_inbox import issue_test_certificate

from owner_gateway_thunderbird import BODY, MESSAGE_ID, SUBJECT

STATE: Final = Path("/var/lib/volparossa-mail")
LIB: Final = Path("/usr/local/libexec/volparossa-mail")
OWNER: Final = "owner@volparossa.test"
MX: Final = "mx.volparossa.test"
GATEWAY: Final = "192.0.2.10"
SENDER: Final = "192.0.2.20"
TLS: Final = Path("/etc/postfix/tls")
OWNER_SETUP_ERRORS: Final = {
    b"run under the service account in a private loopback namespace": "owner_setup_namespace",
    b"a private state directory owned by the service account is required": "owner_setup_state_directory",
    b"Stalwart setup listener did not become ready": "owner_setup_listener_timeout",
    b"Stalwart did not finish writing the mailbox": "owner_setup_server_shutdown_timeout",
    b"Stalwart did not accept the setup request": "owner_setup_request_rejected",
    b"Stalwart did not create x:Domain": "owner_setup_domain_rejected",
    b"Stalwart did not create x:Account": "owner_setup_account_rejected",
    b"Stalwart did not create x:NetworkListener": "owner_setup_listener_rejected",
    b"Stalwart did not create x:MtaStageAuth": "owner_setup_auth_policy_rejected",
    b"owner session did not match the created mailbox": "owner_setup_session_mismatch",
    b"the server did not advertise its loopback JMAP endpoint": "owner_setup_endpoint_mismatch",
    b"owner inbox did not become available": "owner_setup_inbox_unavailable",
    b"owner IMAPS failed certificate, account or Inbox verification": "owner_setup_imaps_verification_failed",
    b"SQLite did not verify the new mailbox": "owner_setup_database_validation_failed",
    b"PermissionError": "owner_setup_permission",
    b"FileNotFoundError": "owner_setup_input_missing",
    b"OperationalError": "owner_setup_database_error",
    b"TimeoutError": "owner_setup_request_timeout",
}


class TrialFailure(RuntimeError):
    def __init__(self, code: str, *, owner_exit_status: int | None = None) -> None:
        super().__init__(code)
        self.owner_exit_status = owner_exit_status


@dataclass(frozen=True, slots=True)
class QueuedMail:
    queue_name: str
    queue_id: str
    sender: str
    recipients: tuple[str, ...]


def check(condition: bool, code: str) -> None:
    if not condition:
        raise TrialFailure(code)


def command(args: list[str | Path]) -> bytes:
    result = subprocess.run(args, capture_output=True, timeout=100, check=False)
    check(result.returncode == 0, Path(args[0]).name + "_command_failed")
    check(len(result.stdout) <= 1_048_576, "fixture_output_limit")
    return result.stdout


def preflight() -> None:
    check(os.environ.get("VOLPAROSSA_GATEWAY_TRIAL") == "1" and Path("/.dockerenv").is_file()
          and os.geteuid() == 0 and socket.if_nameindex() == [(1, "lo")], "disposable_container_required")
    release = Path("/etc/os-release").read_text()
    check('ID=debian\n' in release and 'VERSION_ID="13"' in release, "debian_13_required")
    check(not Path("/proc/net/route").read_text().splitlines()[1:], "external_route_present")
    addresses = json.loads(command(["ip", "-j", "address", "show", "dev", "lo"]))
    check({GATEWAY, SENDER} <= {item["local"] for link in addresses for item in link["addr_info"]},
          "fixture_addresses_required")
    check(socket.gethostbyname(MX) == GATEWAY, "fixture_hostname_required")
    check(not STATE.exists() and not LIB.exists(), "fresh_owner_paths_required")
    check(subprocess.run(["postfix", "status"], capture_output=True, timeout=5).returncode != 0,
          "existing_postfix_refused")


def prepare_owner(password: str, certificate: Path, key: Path) -> None:
    owner = pwd.getpwnam("volparossa-mail")
    check(owner.pw_uid != 0, "unprivileged_owner_required")
    command(["install", "-d", "-m", "0755", LIB.parent, LIB])
    for name in ("store.json", "initialize-owner.py"):
        shutil.copyfile(SOURCE / "packaging/systemd" / name, LIB / name)
        (LIB / name).chmod(0o644)
    shutil.copyfile("/inputs/stalwart", LIB / "stalwart")
    (LIB / "stalwart").chmod(0o755)
    check_stalwart_startup(owner)
    STATE.mkdir(mode=0o700)
    os.chown(STATE, owner.pw_uid, owner.pw_gid)
    result = subprocess.run([sys.executable, "-B", LIB / "initialize-owner.py", OWNER,
                            "--imap-cert", certificate, "--imap-key", key],
        input=(password + "\n").encode(), capture_output=True, timeout=180, cwd=STATE,
        user=owner.pw_uid, group=owner.pw_gid, extra_groups=[])
    if result.returncode != 0:
        code, owner_exit_status = owner_setup_error(result.stderr)
        raise TrialFailure(code, owner_exit_status=owner_exit_status)
    check(result.stdout == b"Owner mailbox ready for the VOLPAROSSA Mail service.\n",
          "owner_setup_success_response_invalid")


def check_stalwart_startup(owner: pwd.struct_passwd) -> None:
    probe = subprocess.run([LIB / "stalwart", "--version"], stdin=subprocess.DEVNULL, capture_output=True,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, timeout=15,
        user=owner.pw_uid, group=owner.pw_gid, extra_groups=[])
    if probe.returncode == 0:
        return
    code = "owner_startup_probe_failed"
    if (probe.returncode == 101 and b"Failed to load the platform certificate verifier" in probe.stderr
            and b"No CA certificates were loaded from the system" in probe.stderr):
        code = "owner_startup_system_trust_empty"
    raise TrialFailure(code, owner_exit_status=probe.returncode)


def owner_setup_error(stderr: bytes) -> tuple[str, int | None]:
    if stderr.startswith(b"Mailbox initialization failed (") and stderr.endswith(b")\n"):
        detail = stderr.removeprefix(b"Mailbox initialization failed (").removesuffix(b")\n")
        process_error = re.fullmatch(
            rb"Stalwart (stopped during initialization|did not shut down cleanly) \(exit status (-?[0-9]{1,3})\)",
            detail,
        )
        if process_error and -64 <= int(process_error[2]) <= 255:
            code = ("owner_setup_server_exited" if process_error[1] == b"stopped during initialization"
                    else "owner_setup_server_shutdown_failed")
            return code, int(process_error[2])
        return OWNER_SETUP_ERRORS.get(detail, "owner_setup_unclassified"), None
    return "owner_setup_unclassified", None


def missing_stalwart_libraries() -> list[str] | None:
    try:
        owner = pwd.getpwnam("volparossa-mail")
        loader = subprocess.run(["ldd", LIB / "stalwart"], capture_output=True, timeout=5,
                                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                                user=owner.pw_uid, group=owner.pw_gid, extra_groups=[])
    except (KeyError, OSError, subprocess.SubprocessError):
        return None
    if len(loader.stdout) > 16384:
        return None
    names = re.findall(rb"^[ \t]*(lib[A-Za-z0-9_+.-]{1,60}\.so(?:\.[0-9]{1,3}){0,4}) => not found$",
                       loader.stdout, re.MULTILINE)
    if loader.returncode != 0 and not names:
        return None
    return sorted({name.decode("ascii") for name in names})[:16]


@contextmanager
def stalwart(password: str) -> Iterator[str]:
    owner = pwd.getpwnam("volparossa-mail")
    env = {"PATH": "/usr/bin:/bin", "STALWART_HOSTNAME": MX,
           "STALWART_PUBLIC_URL": "http://127.0.0.1:8080"}
    with subprocess.Popen([LIB / "stalwart", "--config", LIB / "store.json"], cwd=STATE, env=env,
            user=owner.pw_uid, group=owner.pw_gid, extra_groups=[], start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            deadline = time.monotonic() + 80
            while True:
                check(process.poll() is None, "owner_server_exited")
                try:
                    session = server.http(OWNER, password, "/jmap/session")
                    break
                except (ConnectionError, urllib.error.URLError, TimeoutError):
                    check(time.monotonic() < deadline, "owner_readiness_timeout")
                    time.sleep(0.1)
            account = session["primaryAccounts"][server.MAIL]
            server.verify_owner(OWNER, password, account)
            yield account
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGINT)
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)
                raise TrialFailure("owner_shutdown_timeout") from None
            check(process.returncode == 0, "owner_shutdown_failed")
            check(server.group_join(process), "owner_process_group_remains")


def configure_gateway() -> str:
    TLS.mkdir(mode=0o755)
    TLS.chmod(0o755)
    command(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-subj", "/CN=VOLPAROSSA gateway trial CA", "-addext", "basicConstraints=critical,CA:TRUE",
             "-addext", "keyUsage=critical,keyCertSign,cRLSign",
             "-keyout", TLS / "ca-key.pem", "-out", TLS / "ca.pem"])
    command(["openssl", "req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={MX}",
             "-keyout", TLS / "mx-key.pem", "-out", TLS / "mx.csr"])
    extension = TLS / "extensions.cnf"
    extension.write_text(f"subjectAltName=DNS:{MX}\nbasicConstraints=critical,CA:FALSE\n"
                         "keyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n")
    command(["openssl", "x509", "-req", "-days", "1", "-in", TLS / "mx.csr", "-CA", TLS / "ca.pem",
             "-CAkey", TLS / "ca-key.pem", "-CAcreateserial", "-extfile", extension, "-out", TLS / "mx-chain.pem"])
    for name in ("ca-key.pem", "mx-key.pem"):
        (TLS / name).chmod(0o600)
    for name in ("ca.pem", "mx-chain.pem"):
        (TLS / name).chmod(0o644)
    fragment = (SOURCE / "packaging/postfix/owner-gateway.cf").read_text(encoding="ascii").removesuffix("\n")
    configured = fragment.replace("example.org", "volparossa.test")
    Path("/etc/postfix/main.cf").write_text(configured + "\nsmtpd_peername_lookup = no\nsmtp_connect_timeout = 5s\n")
    Path("/etc/postfix/main.cf").chmod(0o644)
    Path("/etc/postfix/volparossa_recipients").write_text(OWNER + " OK\n")
    command(["postmap", "hash:/etc/postfix/volparossa_recipients"])
    for name in ("volparossa_recipients", "volparossa_recipients.db"):
        Path("/etc/postfix", name).chmod(0o644)
    command(["postfix", "check"])
    return hashlib.sha256(fragment.encode()).hexdigest()


@contextmanager
def gateway() -> Iterator[ssl.SSLContext]:
    context = ssl.create_default_context(cafile=TLS / "ca.pem")
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    command(["postfix", "start"])
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                with socket.create_connection((GATEWAY, 25), timeout=1, source_address=(SENDER, 0)):
                    break
            except ConnectionRefusedError:
                check(time.monotonic() < deadline, "gateway_readiness_timeout")
                time.sleep(0.1)
        yield context
    finally:
        command(["postfix", "stop"])
        check(subprocess.run(["postfix", "status"], capture_output=True, timeout=5).returncode != 0,
              "gateway_shutdown_failed")


def submit(message: bytes, context: ssl.SSLContext) -> tuple[str, tuple[int, int]]:
    with smtplib.SMTP(MX, 25, local_hostname="visitor.example.test", source_address=(SENDER, 0), timeout=90) as client:
        check(client.ehlo()[0] == 250 and client.has_extn("starttls"), "starttls_unavailable")
        check(client.starttls(context=context)[0] == 220 and client.ehlo()[0] == 250, "starttls_failed")
        check(client.mail("visitor@example.test")[0] == 250, "sender_refused")
        rejected = (client.rcpt("absent@volparossa.test")[0], client.rcpt("other@external.test")[0])
        check(all(500 <= code < 600 for code in rejected), "gateway_recipient_boundary_failed")
        check(client.rcpt(OWNER)[0] == 250, "owner_recipient_refused")
        code, reply = client.data(message)
        matched = re.search(rb"queued as ([A-Za-z0-9]+)(?:\s|$)", reply)
        check(code == 250 and matched is not None, "gateway_data_unconfirmed")
        return matched[1].decode("ascii"), rejected


def inbox(password: str, account: str, messages: tuple[bytes, ...]) -> tuple[str, ...]:
    deadline = time.monotonic() + 80
    while True:
        ids = server.call(OWNER, password, "Email/query", {"accountId": account, "limit": 3})["ids"]
        check(len(ids) <= len(messages), "duplicate_mail_received")
        if len(ids) == len(messages):
            raw = [mailbox.inbox_mime(OWNER, password, account, mail_id) for mail_id in ids]
            check(all(sum(item.endswith(message) for item in raw) == 1 for message in messages), "gateway_mime_changed")
            return tuple(sorted(ids))
        check(time.monotonic() < deadline, "gateway_delivery_timeout")
        time.sleep(0.1)


def queue() -> list[QueuedMail]:
    rows = [json.loads(line) for line in command(["postqueue", "-j"]).splitlines()]
    return [QueuedMail(row["queue_name"], row["queue_id"], row["sender"],
                       tuple(item["address"] for item in row["recipients"])) for row in rows]


def wait_queue_drained() -> None:
    deadline = time.monotonic() + 30
    while queue():
        check(time.monotonic() < deadline, "delivered_queue_not_drained")
        time.sleep(0.1)


def open_recovered_message(work: Path, ca: Path, password: str) -> dict:
    reader = pwd.getpwnam("nobody")
    owner = pwd.getpwnam("volparossa-mail")
    check(reader.pw_uid not in (0, owner.pw_uid), "separate_thunderbird_user_required")
    home = work / "reader"
    runtime = home / "runtime"
    runtime.mkdir(mode=0o700, parents=True)
    trust = home / "imap-ca.pem"
    shutil.copyfile(ca, trust)
    for path in (home, runtime, trust):
        os.chown(path, reader.pw_uid, reader.pw_gid)
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8",
           "TMPDIR": str(home), "XDG_RUNTIME_DIR": str(runtime), "MOZ_CRASHREPORTER_DISABLE": "1"}
    result = subprocess.run(
        ["xvfb-run", "-a", "-s", "-screen 0 1280x960x24 -nolisten tcp",
         sys.executable, "-B", SOURCE / "tests/owner_gateway_thunderbird.py", home, OWNER],
        input=(password + "\n").encode(), capture_output=True, env=env, timeout=160,
        user=reader.pw_uid, group=reader.pw_gid, extra_groups=[])
    check(len(result.stdout) <= 1024, "thunderbird_receipt_too_large")
    if not result.stdout:
        raise TrialFailure("thunderbird_display_failed")
    receipt = json.loads(result.stdout)
    if result.returncode:
        phase = receipt.get("phase", "")
        check(isinstance(phase, str) and re.fullmatch(r"[a-z-]{1,40}", phase) is not None,
              "thunderbird_failure_unclassified")
        raise TrialFailure("reader_" + phase.replace("-", "_"))
    check(receipt.get("passed") is True and not port_open(2828), "thunderbird_exit_unverified")
    return receipt


def delivery(work: Path, ca: Path, password: str) -> dict:
    fragment_sha = configure_gateway()
    postfix_version = command(["postconf", "-h", "mail_version"]).decode("ascii").strip()
    check(re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", postfix_version) is not None, "invalid_postfix_version")
    first = mailbox.MESSAGE.replace(b"after-quit@example.test", b"gateway-online@example.test")
    second = (mailbox.MESSAGE.replace(b"after-quit@example.test", MESSAGE_ID.encode("ascii"))
              .replace(b"Owner mailbox reception", SUBJECT.encode("ascii"))
              .replace(b"Synthetic visitor message.", BODY.encode("ascii")))
    with gateway() as context:
        with stalwart(password) as account:
            for port in (2525, 8080, 2993):
                try:
                    with socket.create_connection((GATEWAY, port), timeout=2, source_address=(SENDER, 0)):
                        raise TrialFailure("private_mailbox_exposed")
                except ConnectionRefusedError:
                    pass
            for host, trusted in ((MX, ssl.create_default_context()), (GATEWAY, context)):
                try:
                    with smtplib.SMTP(host, 25, source_address=(SENDER, 0), timeout=10) as client:
                        client.starttls(context=trusted)
                except ssl.SSLCertVerificationError:
                    pass
                else:
                    raise TrialFailure("invalid_gateway_certificate_accepted")
            check(not port_open(2828), "thunderbird_open_before_delivery")
            _, rejected = submit(first, context)
            initial_ids = inbox(password, account, (first,))
            wait_queue_drained()
        try:
            with socket.create_connection(("127.0.0.1", mailbox.SMTP_PORT), timeout=2):
                raise TrialFailure("owner_smtp_still_listening")
        except ConnectionRefusedError:
            pass
        database = (STATE / "store.sqlite").stat()
        check(not port_open(2828), "thunderbird_open_before_queue")
        queued_id, _ = submit(second, context)
        deadline = time.monotonic() + 30
        while True:
            pending = queue()
            check(all(item.queue_id == queued_id for item in pending), "queued_message_identity_changed")
            deferred = [item for item in pending if item.queue_name == "deferred"]
            if deferred:
                check(all(item.sender == "visitor@example.test" and item.recipients == (OWNER,)
                          for item in deferred), "queued_envelope_changed")
                break
            check(time.monotonic() < deadline, "queue_deferral_timeout")
            time.sleep(0.1)
        with stalwart(password) as reopened:
            check(reopened == account and (STATE / "store.sqlite").stat().st_ino == database.st_ino,
                  "owner_store_replaced")
            command(["postqueue", "-i", queued_id])
            delivered_ids = inbox(password, reopened, (first, second))
            check(set(initial_ids) < set(delivered_ids), "original_delivery_lost")
            wait_queue_drained()
            check(inbox(password, reopened, (first, second)) == delivered_ids, "duplicate_delivery_after_flush")
            native = open_recovered_message(work, ca, password)
    with (LIB / "stalwart").open("rb") as binary:
        server_sha = hashlib.file_digest(binary, "sha256").hexdigest()
    return {"passed": True, "isolated_gateway": True, "owner_startup_probe_passed": True, "packaged_owner_initialized": True,
            "tls_hostname_verified": True, "unknown_certificate_rejected": True, "wrong_hostname_rejected": True,
            "unknown_recipient_status": rejected[0], "external_recipient_status": rejected[1],
            "private_mailbox_ports_refused": True, "online_mime_verified": True, "offline_mail_queued": True,
            "same_queue_id_verified": True, "same_mailbox_reopened": True, "recovered_mime_verified": True,
            "inbox_messages": len(delivered_ids), "queue_drained": True, "services_stopped": True,
            "documented_config_sha256": fragment_sha, "postfix_version": postfix_version, "server_sha256": server_sha,
            "thunderbird_closed_during_submission": True, "thunderbird_inbox": native}


def run() -> dict:
    preflight()
    os.umask(0o077)
    password = secrets.token_urlsafe(32)
    owner = pwd.getpwnam("volparossa-mail")
    with tempfile.TemporaryDirectory(prefix="volparossa-gateway-", dir="/tmp") as directory:
        work = Path(directory)
        work.chmod(0o711)
        ca, certificate, key = issue_test_certificate(work)
        for path in (certificate.parent, certificate, key):
            os.chown(path, owner.pw_uid, owner.pw_gid)
        prepare_owner(password, certificate, key)
        certificate.unlink()
        key.unlink()
        result = delivery(work, ca, password)
    check(not work.exists(), "thunderbird_profile_retained")
    return result | {"thunderbird_profile_removed": True}


if __name__ == "__main__":
    try:
        print(json.dumps(run()))
    except TrialFailure as error:
        code = str(error)
        failure: dict[str, bool | int | str | list[str] | None] = {"passed": False, "error": code}
        if error.owner_exit_status is not None:
            failure["owner_process_exit_status"] = error.owner_exit_status
        if code in ("owner_setup_server_exited", "owner_setup_server_shutdown_failed"):
            failure["missing_stalwart_libraries"] = missing_stalwart_libraries()
        print(json.dumps(failure))
        sys.exit(1)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, smtplib.SMTPException) as error:
        print(json.dumps({"passed": False, "error": type(error).__name__}))
        sys.exit(1)
