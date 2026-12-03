#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-only
"""Thunderbird native messaging bridge to the owner's address-bound peer sender."""

import base64
from collections.abc import Callable, Iterator
from contextlib import contextmanager
import ctypes
from email import policy
from email.parser import BytesParser
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
import tempfile
import time
from typing import BinaryIO

OWNER = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "volparossa/mail"
SENDER = Path(__file__).resolve().with_name("send_selected.py")
NODE = Path.home() / ".mozilla/native-messaging-hosts/org.volparossa.peer_mail.node"
MAX_MIME = 4 * 1024 * 1024
MAX_STORED = MAX_MIME + 65536
MAX_FRAME = 4 * ((MAX_STORED + 2) // 3) + 512
REVIEW = "review_selected_draft"
SEND = "send_selected_draft"
HEALTH = "check_managed_health"
CLASSIFY = "classify_compose_route"
SIGNAL_MODULE = "node_modules/@signalapp/libsignal-client/prebuilds/linux-x64/@signalapp+libsignal-client.node"
SIGNAL_MODULE_SHA256 = "e24a9e4c701686327d602944de2fc383bccf1b93c371661dd5998f97d8aed7d4"
SIGNAL_HEALTH_OK = b"VOLPAROSSA managed Signal health 1\n"
# Thunderbird records these headers in its local draft store. They can contain
# owner-side folder names, labels and identity keys, outside the correspondence.
LOCAL_HEADERS = {
    b"x-mozilla-status",
    b"x-mozilla-status2",
    b"x-mozilla-keys",
    b"x-mozilla-draft-info",
    b"x-account-key",
    b"x-identity-key",
    b"fcc",
    b"x-mozilla-fcc",
    b"x-mozilla-identity-key",
    b"x-mozilla-account-key",
    b"x-mozilla-news-host",
}
ATTACHMENT_MARKERS = {"x-mozilla-cloud-part", "x-mozilla-external-attachment-url", "x-mozilla-altered"}
MAY_HAVE_PLACEHOLDER = re.compile(
    b"^(?:" + b"|".join(name.encode("ascii") for name in sorted(ATTACHMENT_MARKERS)) + b"):", re.I | re.M
)


class IncompleteAttachment(ValueError):
    pass


class TooLarge(ValueError):
    pass


class ProfileLock(ctypes.Structure):
    _fields_ = [("l_type", ctypes.c_short), ("l_whence", ctypes.c_short),
                ("l_start", ctypes.c_int64), ("l_len", ctypes.c_int64), ("l_pid", ctypes.c_int)]


@contextmanager
def enrolled_profile_process(profile: Path) -> Iterator[Callable[[], None]]:
    if sys.platform != "linux" or os.uname().machine != "x86_64" or ctypes.sizeof(ProfileLock) != 32:
        raise ValueError("unsupported managed Mail profile lock ABI")
    lock = profile / ".parentlock"
    fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o022):
            raise ValueError("invalid managed Mail profile lock")

        def verify() -> None:
            if not os.path.samestat(info, lock.lstat()):
                raise ValueError("managed Mail profile lock was replaced")
            query = ProfileLock(fcntl.F_WRLCK, os.SEEK_SET, 0, 0, 0)
            held = ProfileLock.from_buffer_copy(fcntl.fcntl(stream.fileno(), fcntl.F_GETLK, bytes(query)))
            if (held.l_type != fcntl.F_WRLCK or held.l_whence != os.SEEK_SET
                    or held.l_start != 0 or held.l_len != 0 or held.l_pid != os.getppid()):
                raise ValueError("the requesting Thunderbird process does not hold the enrolled profile")

        verify()
        yield verify


def managed_record_path():
    package = SENDER.parents[2]
    if package.name != "package" or package.parent.name != "current":
        return None
    return package.parent / "release.json"


@contextmanager
def managed_file(path: Path, maximum: int, *, private: bool = False) -> Iterator[BinaryIO]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or info.st_mode & 0o022 or not 0 < info.st_size <= maximum
                or (private and stat.S_IMODE(info.st_mode) != 0o600)):
            raise ValueError("invalid managed Mail file")
        yield stream
        if stream.tell() != info.st_size:
            raise ValueError("managed Mail file changed while reading")


def managed_bytes(path: Path, maximum: int, *, private: bool = False) -> bytes:
    with managed_file(path, maximum, private=private) as stream:
        return stream.read(maximum + 1)


def managed_addon_version():
    record = managed_record_path()
    if record is None:
        return None
    release = json.loads(managed_bytes(record, 4096, private=True))
    version = release.get("addon_version")
    if (type(release.get("managed_protocol")) is not int or release["managed_protocol"] != 1
            or not isinstance(version, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", version)):
        raise ValueError("invalid managed Mail add-on version")
    return version


@contextmanager
def hold_managed_registration():
    if managed_record_path() is None:
        yield None
        return
    fd = os.open(NODE.with_suffix(".lock"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("invalid managed Mail registration lock")
        fcntl.flock(fd, fcntl.LOCK_SH)
        yield managed_addon_version()
    finally:
        os.close(fd)


def receive(stream, managed_version=None):
    header = stream.read(4)
    if len(header) != 4:
        raise ValueError("incomplete frame")
    (length,) = struct.unpack("=I", header)
    if not 0 < length <= MAX_FRAME:
        raise ValueError("frame size")
    payload = stream.read(length)
    if len(payload) != length:
        raise ValueError("incomplete request")
    request = json.loads(payload)
    if isinstance(request, dict) and request.get("operation") == CLASSIFY:
        if (set(request) != {"version", "operation", "addon_version", "sender", "recipient"}
                or type(request["version"]) is not int or request["version"] != 1
                or not isinstance(request["addon_version"], str)
                or (managed_version is not None and request["addon_version"] != managed_version)):
            raise ValueError("unsupported route request")
        sender, recipient = request["sender"], request["recipient"]
        if any(not isinstance(value, str) or not re.fullmatch(r"[^\x00-\x1f\x7f]{1,512}", value)
               for value in (sender, recipient)):
            raise ValueError("invalid compose address")
        return CLASSIFY, f"From: {sender}\r\nTo: {recipient}\r\n\r\n".encode()
    if isinstance(request, dict) and request.get("operation") == HEALTH:
        if (set(request) != {"version", "operation", "addon_version"}
                or type(request["version"]) is not int or request["version"] != 1
                or managed_version is None or request["addon_version"] != managed_version):
            raise ValueError("unsupported managed Mail health request")
        return HEALTH, b""
    required = {"version", "operation", "message"}
    if (
        not isinstance(request, dict)
        or set(request) not in (required, required | {"addon_version"})
        or type(request["version"]) is not int
        or request["version"] != 1
        or request["operation"] not in (REVIEW, SEND)
        or not isinstance(request["message"], str)
        or ("addon_version" in request and not isinstance(request["addon_version"], str))
    ):
        raise ValueError("unsupported request")
    if managed_version is not None and request.get("addon_version") != managed_version:
        raise ValueError("the managed Thunderbird add-on and host versions differ")
    mime = base64.b64decode(request["message"], validate=True)
    if not 0 < len(mime) <= MAX_STORED:
        raise ValueError("draft size")
    message = correspondence(mime)
    if len(message) > MAX_MIME:
        raise TooLarge()
    return request["operation"], message


def correspondence(draft):
    # Retain each original header octet and the entire MIME body, including its
    # line endings and transfer encoding. Do not reserialize the message.
    boundary = re.search(rb"\r?\n\r?\n", draft[:65540])
    if boundary is None or boundary.start() > 65536:
        raise ValueError("missing bounded mail headers")
    # Filelink drafts and detached attachments can retain a local filename,
    # provider account or provider-specific data instead of the file bytes.
    # A literal header name quoted in ordinary body text is safe to preserve.
    if MAY_HAVE_PLACEHOLDER.search(draft):
        parsed = BytesParser(policy=policy.compat32).parsebytes(draft)
        for part in parsed.walk():
            if part.defects or ATTACHMENT_MARKERS.intersection(name.lower() for name in part.keys()):
                raise IncompleteAttachment()
    fields = []
    keep = None
    for line in draft[: boundary.start()].splitlines(keepends=True):
        if not line.startswith((b" ", b"\t")):
            name, separator, _ = line.partition(b":")
            if not separator or not re.fullmatch(rb"[!-9;-~]+", name):
                raise ValueError("malformed mail header")
            keep = name.lower() not in LOCAL_HEADERS
        elif keep is None:
            raise ValueError("invalid continuation")
        if keep:
            fields.append(line)
    if not fields:
        raise ValueError("draft has no correspondence headers")
    # The separator begins at the line ending of the final stored field, which
    # may itself have been local metadata.
    headers = b"".join(fields).rstrip(b"\r\n")
    return headers + draft[boundary.start() :]


def signal_runtime_check(package: Path) -> None:
    module = package.parents[1] / SIGNAL_MODULE
    if module.resolve(strict=True) != module:
        raise ValueError("invalid managed Signal module path")
    digest = hashlib.sha256()
    maximum = 128 * 1024 * 1024
    with managed_file(module, maximum) as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            if stream.tell() > maximum:
                raise ValueError("managed Signal module exceeds its size bound")
    if digest.hexdigest() != SIGNAL_MODULE_SHA256:
        raise ValueError("managed Signal module differs from the selected build")
    if not NODE.is_symlink():
        raise ValueError("managed Mail requires its selected Node runtime")
    node = NODE.resolve(strict=True)
    info = node.stat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid())
            or info.st_mode & 0o022 or not os.access(node, os.X_OK)):
        raise ValueError("invalid managed Node runtime")
    script = ("import {pathToFileURL} from 'node:url';"
              "const {makeLocal}=await import(pathToFileURL(process.argv[1]));"
              "if(JSON.parse(makeLocal(()=>{}).toString()).version!==1) process.exit(1);"
              "process.stdout.write('VOLPAROSSA managed Signal health 1\\n');")
    with tempfile.TemporaryFile() as output:
        subprocess.run([node, "--input-type=module", "--eval", script,
                        package / "integration/signal-mail/protocol.mjs"],
                       stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
                       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, timeout=15, check=True)
        if output.tell() != len(SIGNAL_HEALTH_OK):
            raise ValueError("managed Signal runtime did not complete its self-check")
        output.seek(0)
        if output.read(len(SIGNAL_HEALTH_OK)) != SIGNAL_HEALTH_OK:
            raise ValueError("managed Signal runtime returned an invalid self-check")


def managed_health() -> dict[str, str]:
    record = managed_record_path()
    if record is None:
        raise ValueError("managed Mail health requires an enrolled package")
    release = json.loads(managed_bytes(record, 4096, private=True))
    if (release.get("addon_version") != managed_addon_version()
            or any(not isinstance(release.get(name), str) or not re.fullmatch(r"[0-9a-f]{64}", release[name])
                   for name in ("sha256", "xpi_sha256"))):
        raise ValueError("managed Mail release cannot identify its installation")
    package = record.parent / "package"
    enrolled = json.loads(managed_bytes(record.parent.parent / "enrollment.json", 4096, private=True))
    if set(enrolled) != {"profile", "profile_device", "profile_inode", "policy"}:
        raise ValueError("invalid managed Mail enrollment")
    profile = Path(enrolled["profile"])
    info = profile.lstat()
    if (not profile.is_absolute() or profile.resolve(strict=True) != profile
            or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022
            or type(enrolled["profile_device"]) is not int or type(enrolled["profile_inode"]) is not int
            or (info.st_dev, info.st_ino) != (enrolled["profile_device"], enrolled["profile_inode"])):
        raise ValueError("managed Mail profile identity changed")
    with enrolled_profile_process(profile) as verify_browser:
        result = "failed"
        try:
            for xpi in (package / "volparossa-peer-draft.xpi",
                        profile / "extensions/volparossa-peer-draft@volparossa.local.xpi"):
                if (xpi.resolve(strict=True) != xpi
                        or hashlib.sha256(managed_bytes(xpi, 2 * 1024 * 1024)).hexdigest() != release["xpi_sha256"]):
                    raise ValueError("managed Mail installed extension differs from the selected build")
            signal_runtime_check(package)
            result = "passed"
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            result = "failed"
        receipt = {"release_sha256": release["sha256"], "xpi_sha256": release["xpi_sha256"],
                   "addon_version": release["addon_version"], "result": result, "checked_at_unix": int(time.time())}
        with tempfile.TemporaryDirectory(dir=record.parent) as temp:
            candidate = Path(temp) / "health.json"
            with candidate.open("xb") as output:
                os.fchmod(output.fileno(), 0o600)
                output.write(json.dumps(receipt, sort_keys=True).encode("ascii"))
                output.flush()
                os.fsync(output.fileno())
            verify_browser()
            os.replace(candidate, record.parent / "health.json")
        fd = os.open(record.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return {"status": "managed_health_" + result}


def process(operation, mime):
    if operation == HEALTH:
        return managed_health()
    # Each saved original has a stable operation ID across popup and process restarts.
    selection = hashlib.sha256(b"VOLPAROSSA Thunderbird saved draft v1\0" + mime).hexdigest()
    if operation == CLASSIFY:
        args, timeout = ["--classify"], 5
    elif operation == REVIEW:
        args, timeout = ["--review"], 15
    else:
        # Older registrations rely on the desktop PATH until registered again.
        runtime = ["--node", NODE.resolve(strict=True)] if NODE.is_symlink() else []
        args, timeout = ["--stdin", *runtime], 1300
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(
            [sys.executable, "-I", "-B", SENDER, "--owner", OWNER, "--id", selection, *args],
            input=mime,
            stdout=output,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
        )
        if not 0 < output.tell() <= 8192:
            return {"status": "unconfirmed"}
        output.seek(0)
        reply = json.load(output)
    if result.returncode == 3 and reply.get("status") == "ordinary_mail_required":
        if operation != CLASSIFY or reply.get("reason") in ("sender_not_owner", "no_trusted_recipient"):
            return {"status": "ordinary_mail_required"}
        return {"status": "unconfirmed"}
    if operation == CLASSIFY:
        return {"status": "prefer_paired"} if result.returncode == 0 and reply == {
            "status": "prefer_paired",
        } else {"status": "unconfirmed"}
    if operation == REVIEW:
        return reply if result.returncode == 0 and reply in (
            {"status": "ready_for_private_delivery"}, {"status": "existing_selection"},
        ) else {"status": "unconfirmed"}
    if (result.returncode == 4 and reply.get("status") == "message_too_large"
            and reply.get("limit_bytes") == MAX_MIME
            and reply.get("reason") in ("input_exceeds_limit", "encrypted_packet_exceeds_limit")):
        return {"status": "message_too_large"}
    if (
        result.returncode == 0
        and reply.get("status") == "provider_custody"
        and reply.get("confirmed_providers") == 2
        and re.fullmatch("[0-9a-f]{64}", reply.get("message_id", ""))
    ):
        return {"status": "in_custody", "confirmed_providers": 2, "message_id": reply["message_id"]}
    return {"status": "unconfirmed"}


def main():
    os.umask(0o077)
    try:
        with hold_managed_registration() as managed_version:
            reply = process(*receive(sys.stdin.buffer, managed_version))
    except IncompleteAttachment:
        reply = {"status": "attachment_unavailable"}
    except TooLarge:
        reply = {"status": "message_too_large"}
    except (OSError, ValueError, TypeError, AttributeError, RecursionError, subprocess.SubprocessError):
        reply = {"status": "unconfirmed"}
    encoded = json.dumps(reply).encode("ascii")
    sys.stdout.buffer.write(struct.pack("=I", len(encoded)) + encoded)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
