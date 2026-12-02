#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-only
import json
import os
from pathlib import Path
import re
import select
import socket
import stat
import struct
import sys
from collections.abc import Iterator
from typing import Final

MAX_REQUEST: Final = 32_768
MAX_RESPONSE: Final = 65_536
LICENSES: Final = frozenset({"GPL-3.0-only", "CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0"})
IDENTIFIER: Final = re.compile(r"[0-9a-f]{32}")
NATIVE: Final = struct.Struct("=I")
CORE: Final = struct.Struct(">I")


class InvalidBridgeInput(ValueError):
    pass


def owner_socket() -> Path:
    directory = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "volparossa/mail"
    descriptor = os.open(directory / "public-compute-socket", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as config:
        info = os.fstat(config.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise InvalidBridgeInput("unsafe socket configuration")
        raw = config.read(109).removesuffix(b"\n")
    if not raw.startswith(b"/") or len(raw) > 107 or b"\0" in raw or b"\n" in raw or b"\r" in raw:
        raise InvalidBridgeInput("invalid local socket path")
    path = Path(os.fsdecode(raw))
    for candidate, mode, check_type in ((path, 0o600, stat.S_ISSOCK), (path.parent, 0o700, stat.S_ISDIR)):
        info = candidate.lstat()
        if not check_type(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != mode:
            raise InvalidBridgeInput("unsafe public service socket")
    return path


class Frames:
    def __init__(self, header: struct.Struct, limit: int) -> None:
        self.header = header
        self.limit = limit
        self.pending = bytearray()

    def read(self, chunk: bytes) -> Iterator[bytes]:
        self.pending.extend(chunk)
        while len(self.pending) >= self.header.size:
            (size,) = self.header.unpack_from(self.pending)
            if not 0 < size <= self.limit:
                raise InvalidBridgeInput("frame size outside protocol limits")
            end = self.header.size + size
            if len(self.pending) < end:
                return
            yield bytes(self.pending[self.header.size:end])
            del self.pending[:end]


def valid_text(value: str, limit: int) -> bool:
    return bool(value.strip()) and "\0" not in value and len(value.encode("utf-8")) <= limit


def public_request(payload: bytes) -> bytes:
    frame = json.loads(payload.decode("utf-8"))
    if (not isinstance(frame, dict) or set(frame) != {"version", "id", "operation"}
            or type(frame["version"]) is not int or frame["version"] != 1
            or not isinstance(frame["id"], str) or not IDENTIFIER.fullmatch(frame["id"])):
        raise InvalidBridgeInput("invalid request envelope")
    operation = frame["operation"]
    if not isinstance(operation, dict):
        raise InvalidBridgeInput("invalid operation")
    match operation.get("type"):
        case "capabilities" if set(operation) == {"type"}:
            pass
        case "cancel" if (set(operation) == {"type", "task_id"}
                          and isinstance(operation["task_id"], str) and IDENTIFIER.fullmatch(operation["task_id"])):
            pass
        case "submit" if (
            set(operation) == {"type", "question", "context", "license", "public_content", "rights_confirmed"}
            and operation["public_content"] is True and operation["rights_confirmed"] is True
            and isinstance(operation["license"], str) and operation["license"] in LICENSES
            and isinstance(operation["question"], str) and valid_text(operation["question"], 512)
            and isinstance(operation["context"], str) and valid_text(operation["context"], 4096)
        ):
            pass
        case _:
            raise InvalidBridgeInput("operation outside public service contract")
    normalized = json.dumps(frame, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(normalized) > MAX_REQUEST:
        raise InvalidBridgeInput("normalized frame exceeds Core limit")
    return CORE.pack(len(normalized)) + normalized


def relay(connection: socket.socket) -> None:
    stdin = sys.stdin.fileno()
    request_frames = Frames(NATIVE, MAX_REQUEST)
    response_frames = Frames(CORE, MAX_RESPONSE)
    while True:
        ready, _, _ = select.select([stdin, connection], [], [])
        if stdin in ready:
            chunk = os.read(stdin, 8192)
            if not chunk:
                return
            for payload in request_frames.read(chunk):
                connection.sendall(public_request(payload))
        if connection in ready:
            chunk = connection.recv(8192)
            if not chunk:
                return
            for payload in response_frames.read(chunk):
                sys.stdout.buffer.write(NATIVE.pack(len(payload)) + payload)
                sys.stdout.buffer.flush()


def main() -> int:
    try:
        path = owner_socket()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(5)
            connection.connect(str(path))
            peer = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            if struct.unpack("3i", peer)[1] != os.geteuid():
                raise InvalidBridgeInput("unexpected public service owner")
            relay(connection)
    except (OSError, InvalidBridgeInput, UnicodeError, json.JSONDecodeError, RecursionError):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
