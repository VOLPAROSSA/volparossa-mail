#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-only
"""Thunderbird native messaging bridge to the owner's address-bound peer sender."""

import base64
from contextlib import contextmanager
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

OWNER = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "volparossa/mail"
SENDER = Path(__file__).resolve().with_name("send_selected.py")
NODE = Path.home() / ".mozilla/native-messaging-hosts/org.volparossa.peer_mail.node"
MAX_MIME = 4 * 1024 * 1024
MAX_STORED = MAX_MIME + 65536
MAX_FRAME = 4 * ((MAX_STORED + 2) // 3) + 512
REVIEW = "review_selected_draft"
SEND = "send_selected_draft"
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


def managed_record_path():
    package = SENDER.parents[2]
    if package.name != "package" or package.parent.name != "current":
        return None
    return package.parent / "release.json"


def managed_addon_version():
    record = managed_record_path()
    if record is None:
        return None
    fd = os.open(record, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 4096):
            raise ValueError("invalid managed Mail release record")
        raw = stream.read(4097)
    if len(raw) != info.st_size:
        raise ValueError("managed Mail release record changed while reading")
    release = json.loads(raw)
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


def process(operation, mime):
    # Each saved original has a stable operation ID across popup and process restarts.
    selection = hashlib.sha256(b"VOLPAROSSA Thunderbird saved draft v1\0" + mime).hexdigest()
    if operation == REVIEW:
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
        return {"status": "ordinary_mail_required"}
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
