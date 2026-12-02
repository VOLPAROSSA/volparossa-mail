# SPDX-License-Identifier: GPL-3.0-only

from contextlib import contextmanager
import json
import os
from pathlib import Path
import runpy
import select
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

HOST = Path(__file__).resolve().parents[1] / "scripts/public_compute_host.py"
REQ = {"version": 1, "id": "a" * 32, "operation": {"type": "capabilities"}}
SUBMIT = {"type": "submit", "question": "Question", "context": "Public text",
          "license": "CC0-1.0", "public_content": True, "rights_confirmed": True}


def frame(payload: dict, order: str) -> bytes:
    data = json.dumps(payload).encode()
    return struct.pack(order + "I", len(data)) + data


def read_frame(read, order: str) -> dict:
    def exact(size: int) -> bytes:
        result = bytearray()
        while len(result) < size:
            data = read(size - len(result))
            if not data:
                raise EOFError("native bridge ended before its reply")
            result.extend(data)
        return bytes(result)

    (size,) = struct.unpack(order + "I", exact(4))
    if not 0 < size <= 65_536:
        raise ValueError("unexpected frame size")
    return json.loads(exact(size))


@contextmanager
def native_host(*, socket_mode: int = 0o600):
    with tempfile.TemporaryDirectory() as folder, socket.socket(socket.AF_UNIX) as listener:
        root = Path(folder)
        config = root / "volparossa/mail"
        config.mkdir(parents=True)
        endpoint = root / "ai.sock"
        listener.bind(str(endpoint))
        endpoint.chmod(socket_mode)
        listener.listen(1)
        listener.settimeout(3)
        setting = config / "public-compute-socket"
        setting.write_text(str(endpoint) + "\n")
        setting.chmod(0o600)
        env = dict(os.environ, XDG_CONFIG_HOME=folder)
        with subprocess.Popen([HOST], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              env=env, bufsize=0) as child:
            try:
                yield listener, child
            finally:
                if child.poll() is None:
                    child.terminate()
                child.wait(timeout=3)


class PublicComputeHost(unittest.TestCase):
    def test_linux_bundle_registers_its_own_host_without_a_source_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive, package, home = root / "mail-ai.tar.gz", root / "package", root / "home"
            package.mkdir()
            home.mkdir()
            subprocess.run([sys.executable, "-B", HOST.with_name("public_compute_install.py"),
                            "bundle", archive], check=True, capture_output=True, timeout=5)
            with tarfile.open(archive, "r:gz") as payload:
                self.assertEqual(set(payload.getnames()), {
                    "LICENSE", "docs/public-ai-linux.md", "scripts/peer_draft_install.py",
                    "scripts/public_compute_install.py", "scripts/public_compute_host.py", "volparossa-public-ai.xpi",
                })
                self.assertTrue(all(member.isfile() for member in payload))
                payload.extractall(package, filter="data")
            endpoint = root / "core-public.sock"
            command = [sys.executable, "-B", package / "scripts/public_compute_install.py",
                       "register", "--socket", endpoint]
            env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"))
            target = home / ".mozilla/native-messaging-hosts/org.volparossa.public_compute.json"
            target.parent.mkdir(parents=True)
            existing = b'{"path": "/previous/native-host"}\n'
            target.write_bytes(existing)
            setting = home / ".config/volparossa/mail/public-compute-socket"
            rejected = subprocess.run(command, cwd=root, env=env, capture_output=True, timeout=5)
            self.assertEqual(rejected.returncode, 2)
            self.assertEqual(target.read_bytes(), existing)
            self.assertFalse(setting.exists())
            target.unlink()
            for _ in range(2):
                result = subprocess.run(command, cwd=root, env=env, check=True, capture_output=True, timeout=5)
                manifest = Path(os.fsdecode(result.stdout).strip())
                registered = json.loads(manifest.read_bytes())
                self.assertEqual(registered["path"], str(package / "scripts/public_compute_host.py"))
                self.assertEqual(registered["allowed_extensions"], ["volparossa-public-ai@volparossa.local"])
                self.assertTrue(os.access(registered["path"], os.X_OK))
                self.assertEqual(setting.read_bytes(), os.fsencode(endpoint) + b"\n")

    def test_registration_discards_only_its_new_setting_if_manifest_publish_fails(self) -> None:
        with mock.patch.object(sys, "path", [str(HOST.parent), *sys.path]):
            installer = runpy.run_path(str(HOST.with_name("public_compute_install.py")))
        register = installer["register"]
        write_once = installer["write_once"]

        def fail_manifest(path, data):
            if path.name == "org.volparossa.public_compute.json":
                raise PermissionError("fixture refused manifest publication")
            return write_once(path, data)

        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            config = home / ".config"
            endpoint = home / "core-public.sock"
            setting = config / "volparossa/mail/public-compute-socket"
            with mock.patch.dict(os.environ, HOME=folder, XDG_CONFIG_HOME=str(config)), \
                    mock.patch.dict(register.__globals__, write_once=fail_manifest):
                with self.assertRaises(PermissionError):
                    register(endpoint)
                self.assertFalse(setting.exists())
                original = os.fsencode(endpoint) + b"\n"
                write_once(setting, original)
                with self.assertRaises(PermissionError):
                    register(endpoint)
                self.assertEqual(setting.read_bytes(), original)

    def test_native_framing_keeps_the_same_core_session_for_cancellation(self) -> None:
        with native_host() as (listener, child):
            with listener.accept()[0] as broker:
                broker.settimeout(3)
                request = frame(REQ, "=")
                child.stdin.write(request[:2])
                child.stdin.write(request[2:])
                self.assertEqual(read_frame(broker.recv, ">"), REQ)
                event = {"version": 1, "id": REQ["id"], "event": "capabilities"}
                reply = frame(event, ">")
                broker.sendall(reply[:3])
                broker.sendall(reply[3:])

                def read(size: int) -> bytes:
                    if not select.select([child.stdout], [], [], 3)[0]:
                        raise TimeoutError("native frame did not arrive")
                    return child.stdout.read(size)

                self.assertEqual(read_frame(read, "="), event)
                submitted = {"version": 1, "id": "b" * 32, "operation": SUBMIT}
                cancel = {"version": 1, "id": "c" * 32, "operation": {"type": "cancel", "task_id": submitted["id"]}}
                child.stdin.write(frame(submitted, "=") + frame(cancel, "="))
                self.assertEqual(read_frame(broker.recv, ">"), submitted)
                self.assertEqual(read_frame(broker.recv, ">"), cancel)
                child.stdin.close()
                self.assertEqual(broker.recv(1), b"")
                self.assertEqual(child.wait(timeout=3), 0)

    def test_unapproved_or_out_of_scope_requests_cannot_reach_core(self) -> None:
        for operation in ({**SUBMIT, "public_content": False}, {**SUBMIT, "rights_confirmed": False}, {"type": "logs"},
                          {"type": "capabilities", "socket": "/alternate"}):
            with self.subTest(operation=operation), native_host() as (listener, child):
                with listener.accept()[0] as broker:
                    broker.settimeout(3)
                    child.stdin.write(frame({**REQ, "operation": operation}, "="))
                    self.assertEqual(broker.recv(1), b"")
                    self.assertEqual(child.wait(timeout=3), 1)

    def test_group_readable_socket_is_refused_before_connecting(self) -> None:
        with native_host(socket_mode=0o660) as (listener, child):
            self.assertEqual(child.wait(timeout=3), 1)
            self.assertFalse(select.select([listener], [], [], 0)[0])
