# SPDX-License-Identifier: GPL-3.0-only
import base64
from contextlib import closing
import gzip
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

loader = importlib.util.spec_from_file_location(
    "peer_draft_host", Path(__file__).resolve().parents[1] / "integration/peer-mail/thunderbird-host.py"
)
host = importlib.util.module_from_spec(loader)
loader.loader.exec_module(host)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import peer_draft_install as installer


def native_host_fixture(package: Path) -> Path:
    executable = package / "integration/peer-mail/thunderbird-host.py"
    executable.parent.mkdir(parents=True)
    executable.write_text("#!/usr/bin/python3\n")
    executable.chmod(0o700)
    return executable


class PeerDraft(unittest.TestCase):
    def test_native_review_uses_pairings_and_preserves_a_retained_send_without_writing(self):
        source = b"From: Sender <sender@example.test>\r\nTo: owner@example.test\r\n\r\nDraft body.\r\n"
        with tempfile.TemporaryDirectory() as temp:
            owner = Path(temp) / "volparossa/mail"

            def native(request):
                payload = json.dumps({"version": 1, **request}).encode()
                run = subprocess.run([sys.executable, "-I", "-B", host.__file__],
                    input=struct.pack("=I", len(payload)) + payload,
                    env=dict(os.environ, XDG_CONFIG_HOME=temp), capture_output=True, timeout=10, check=True)
                self.assertEqual(run.stderr, b"")
                (size,) = struct.unpack("=I", run.stdout[:4])
                self.assertEqual(size, len(run.stdout) - 4)
                return json.loads(run.stdout[4:])

            def preview(raw):
                return native({"operation": host.REVIEW, "message": base64.b64encode(raw).decode()})

            def classify(recipient):
                return native({"operation": host.CLASSIFY, "addon_version": "0.1.8",
                               "sender": "Sender <sender@example.test>", "recipient": recipient})

            self.assertEqual(preview(source), {"status": "ordinary_mail_required"})
            self.assertEqual(classify("owner@example.test"), {"status": "ordinary_mail_required"})
            self.assertFalse(owner.exists())
            owner.mkdir(mode=0o700, parents=True)
            profile = owner / "peer"
            profile.mkdir(mode=0o700)
            book = owner / "address-book.json"
            book.write_text(json.dumps({
                "version": 1, "address": "sender@example.test", "contacts": [
                    {"address": "owner@example.test", "profile": str(profile), "peer_bundle_sha256": "a" * 64,
                     "core_owner_key": "b" * 64, "invitation_hex": "00",
                     "core": {field: str(owner / field) for field in ("executable", "socket", "identity", "passphrase")}}
                ]}))
            book.chmod(0o600)
            self.assertEqual(preview(source), {"status": "ready_for_private_delivery"})
            self.assertEqual(classify("Contact <owner@EXAMPLE.test>"), {"status": "prefer_paired"})
            self.assertEqual(classify("unpaired@example.test"), {"status": "ordinary_mail_required"})
            self.assertEqual(classify("owner@example.test\r\nBcc: other@example.test"), {"status": "unconfirmed"})
            self.assertEqual(classify("Group: owner@example.test;"), {"status": "unconfirmed"})
            unknown = source.replace(b"owner@example.test", b"unpaired@example.test")
            self.assertEqual(preview(unknown), {"status": "ordinary_mail_required"})
            self.assertEqual(set(owner.iterdir()), {profile, book})
            self.assertEqual(list(profile.iterdir()), [])

            retained = owner / "selected-mail.sqlite"
            with closing(sqlite3.connect(retained)) as db, db:
                db.execute("CREATE TABLE selections (id TEXT PRIMARY KEY, digest TEXT)")
                digest = hashlib.sha256(source).hexdigest()
                selection = hashlib.sha256(b"VOLPAROSSA Thunderbird saved draft v1\0" + source).hexdigest()
                db.execute("INSERT INTO selections VALUES (?, ?)", (selection, digest))
            retained.chmod(0o600)
            before = retained.read_bytes()
            book.unlink()
            self.assertEqual(preview(source), {"status": "existing_selection"})
            self.assertEqual(preview(unknown), {"status": "ordinary_mail_required"})
            self.assertEqual(retained.read_bytes(), before)
            self.assertEqual(set(owner.iterdir()), {profile, retained})

    def test_bundle_is_reproducible_and_preserves_a_different_destination(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            first = Path(temp) / "first.tar.gz"
            second = Path(temp) / "second.tar.gz"
            installer.bundle(first)
            installer.bundle(second)
            installer.bundle(first)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            with gzip.GzipFile(first, "rb") as archive:
                self.assertTrue(archive.read(1))
                self.assertEqual(archive.mtime, 0)
            second.write_bytes(b"existing owner file")
            with self.assertRaises(FileExistsError):
                installer.bundle(second)
            self.assertEqual(second.read_bytes(), b"existing owner file")

    def test_registration_reuses_the_selected_runtime_and_preserves_other_files(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, HOME=temp):
            first, second = (Path(temp) / name for name in ("node-a", "node-b"))
            for node in (first, second):
                node.write_text("#!/bin/sh\nexit 0\n")
                node.chmod(0o700)
            manifest = installer.register(first)
            runtime = manifest.with_suffix(".node")
            self.assertEqual(runtime.readlink(), first)
            self.assertEqual(installer.register(second), manifest)
            self.assertEqual(runtime.readlink(), second)
            manifest.write_text("existing owner registration")
            with self.assertRaises(ValueError):
                installer.register(first)
            self.assertEqual(runtime.readlink(), second)
            self.assertEqual(manifest.read_text(), "existing owner registration")

    def test_interrupted_upgrade_reuses_rollback_and_restores_exact_registration(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, HOME=temp):
            root = Path(temp)
            old_host = native_host_fixture(root / "old-package")
            new_host = native_host_fixture(root / "new-package")
            node = root / "node"
            node.write_text("#!/bin/sh\n")
            node.chmod(0o700)
            with patch.object(installer, "HOST", old_host):
                manifest = installer.register(node)
            original = (json.dumps(json.loads(manifest.read_bytes()), sort_keys=True) + "\n").encode()
            manifest.write_bytes(original)
            node_link = manifest.with_suffix(".node")
            unrelated = manifest.with_name("unrelated.json")
            unrelated.write_bytes(b"existing unrelated registration")
            backup = root / "rollback.json"
            replace = os.replace

            def interrupted_switch(source, destination, *args, **kwargs):
                if Path(destination).name == manifest.name:
                    self.assertEqual(manifest.read_bytes(), original)
                    self.assertTrue(backup.is_file())
                    raise OSError("interrupted registration replacement")
                return replace(source, destination, *args, **kwargs)

            def interrupted_after_switch(source, destination, *args, **kwargs):
                result = replace(source, destination, *args, **kwargs)
                if Path(destination).name == manifest.name:
                    raise OSError("interrupted after registration replacement")
                return result

            with patch.object(installer, "HOST", new_host):
                with patch.object(installer, "MAX_BACKUP_BYTES", 64):
                    with self.assertRaisesRegex(ValueError, "rollback record exceeds"):
                        installer.upgrade_host(root / "old-package", backup)
                self.assertEqual(manifest.read_bytes(), original)
                self.assertFalse(backup.exists())
                with patch.object(installer.os, "replace", interrupted_switch):
                    with self.assertRaisesRegex(OSError, "interrupted registration"):
                        installer.upgrade_host(root / "old-package", backup)
                self.assertEqual(manifest.read_bytes(), original)
                receipt = backup.read_bytes()
                with patch.object(installer.os, "replace", interrupted_after_switch):
                    with self.assertRaisesRegex(OSError, "interrupted after registration"):
                        installer.upgrade_host(root / "old-package", backup)
                self.assertEqual(json.loads(manifest.read_bytes())["path"], str(new_host))
                for _ in range(2):
                    installer.upgrade_host(root / "old-package", backup)
                    self.assertEqual(json.loads(manifest.read_bytes())["path"], str(new_host))
                    self.assertEqual(backup.read_bytes(), receipt)
                for _ in range(2):
                    installer.restore_host(backup)
                    self.assertEqual(manifest.read_bytes(), original)
            self.assertEqual(node_link.readlink(), node)
            self.assertEqual(unrelated.read_bytes(), b"existing unrelated registration")

    def test_rollback_refuses_replaced_registration_or_node_binding(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, HOME=temp):
            root = Path(temp)
            old_host = native_host_fixture(root / "old-package")
            new_host = native_host_fixture(root / "new-package")
            node = root / "node"
            node.write_text("#!/bin/sh\n")
            node.chmod(0o700)
            with patch.object(installer, "HOST", old_host):
                manifest = installer.register(node)
            backup = root / "rollback.json"
            unrelated = manifest.with_name("other-registration.json")
            unrelated.write_bytes(b"other extension owns these bytes")
            with patch.object(installer, "HOST", new_host):
                installer.upgrade_host(root / "old-package", backup)
                candidate = manifest.read_bytes()
                manifest.write_bytes(b"later owner registration")
                with self.assertRaises(ValueError):
                    installer.restore_host(backup)
                self.assertEqual(manifest.read_bytes(), b"later owner registration")
                manifest.write_bytes(candidate)
                runtime = manifest.with_suffix(".node")
                runtime.unlink()
                runtime.symlink_to(new_host)
                with self.assertRaises(ValueError):
                    installer.restore_host(backup)
                self.assertEqual(runtime.readlink(), new_host)
                self.assertEqual(manifest.read_bytes(), candidate)
                runtime.unlink()
                runtime.symlink_to(node)
                manifest.unlink()
                manifest.symlink_to(unrelated)
                with self.assertRaises((OSError, ValueError)):
                    installer.restore_host(backup)
                self.assertTrue(manifest.is_symlink())
                self.assertEqual(unrelated.read_bytes(), b"other extension owns these bytes")

    def test_only_embedded_attachments_can_leave_the_owner(self):
        prefix = b'Content-Type: multipart/mixed; boundary="draft"\r\n\r\n--draft\r\n'
        part = b"Content-Type: application/octet-stream\r\n"
        tail = b"\r\nplaceholder\r\n--draft--\r\n"
        for field in (b"X-Mozilla-Cloud-Part: cloudFile;\r\n provider=local", b"x-mozilla-external-attachment-url: file:///example",
                      b"X-Mozilla-Altered: AttachmentDeleted"):
            with self.subTest(field=field):
                with self.assertRaises(host.IncompleteAttachment):
                    host.correspondence(prefix + part + field + b"\r\n" + tail)
                quoted = prefix + b"Content-Type: text/plain\r\n\r\n" + field + tail
                self.assertEqual(host.correspondence(quoted), quoted)

    def test_local_headers_and_their_continuations_stay_on_the_sender(self):
        for nl in (b"\r\n", b"\n"):
            lines = [b"From: Film <sender@example.test>", b"Subject: A", b" B"]
            body = nl.join([b"", b"X-Mozilla-Keys: body text", b"\x00\xff", b""])
            message = nl.join(lines + [body])
            for pos in (0, 1, 3):
                draft = lines[:pos] + [b"x-MOZILLA-Keys: internal", b" more labels"] + lines[pos:]
                self.assertEqual(host.correspondence(nl.join(draft + [body])), message)
            self.assertEqual(host.correspondence(message), message)

    def test_malformed_or_incomplete_native_frames_do_not_start_a_send(self):
        for frame in (b"", struct.pack("=I", host.MAX_FRAME + 1), struct.pack("=I", 100) + b"x"):
            with self.assertRaises(ValueError):
                host.receive(io.BytesIO(frame))
        for source in (b"\tstandalone\r\n\r\nhello", b"x" * 66000 + b"\r\n\r\n"):
            raw = json.dumps(
                {
                    "version": 1,
                    "operation": "send_selected_draft",
                    "message": base64.b64encode(source).decode(),
                }
            ).encode()
            with self.assertRaises(ValueError):
                host.receive(io.BytesIO(struct.pack("=I", len(raw)) + raw))

    def test_managed_host_refuses_a_mixed_addon_version_before_decoding_the_message(self):
        source = b"From: Sender <sender@example.test>\r\nTo: owner@example.test\r\n\r\nDraft body.\r\n"
        request = {"version": 1, "operation": host.REVIEW, "message": base64.b64encode(source).decode()}

        def frame():
            raw = json.dumps(request).encode()
            return io.BytesIO(struct.pack("=I", len(raw)) + raw)

        self.assertEqual(host.receive(frame()), (host.REVIEW, source))
        with self.assertRaisesRegex(ValueError, "versions differ"):
            host.receive(frame(), "0.1.6")
        request["addon_version"] = "0.1.5"
        with self.assertRaisesRegex(ValueError, "versions differ"):
            host.receive(frame(), "0.1.6")
        request["addon_version"] = "0.1.6"
        self.assertEqual(host.receive(frame(), "0.1.6"), (host.REVIEW, source))

    def test_selected_managed_host_requires_its_release_record(self):
        with tempfile.TemporaryDirectory() as work:
            package = Path(work) / "current/package"
            package.mkdir(parents=True)
            with patch.object(host, "SENDER", package / "integration/peer-mail/send_selected.py"):
                with self.assertRaises(FileNotFoundError):
                    host.managed_addon_version()
                record = package.parent / "release.json"
                record.write_text(json.dumps({"managed_protocol": 1, "addon_version": "0.1.6"}))
                record.chmod(0o600)
                self.assertEqual(host.managed_addon_version(), "0.1.6")


class ManagedHealth(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.package = self.root / "current/package"
        self.package.mkdir(mode=0o700, parents=True)
        self.profile = self.root / "profile"
        self.profile.mkdir(mode=0o700)
        (self.profile / "extensions").mkdir(mode=0o700)
        self.xpi = self.profile / "extensions/volparossa-peer-draft@volparossa.local.xpi"
        self.xpi.write_bytes(b"synthetic installed add-on bytes")
        self.xpi.chmod(0o600)
        selected_xpi = self.package / "volparossa-peer-draft.xpi"
        selected_xpi.write_bytes(self.xpi.read_bytes())
        selected_xpi.chmod(0o600)
        self.release = {"managed_protocol": 1, "addon_version": "0.1.7", "sha256": "a" * 64,
                        "xpi_sha256": hashlib.sha256(self.xpi.read_bytes()).hexdigest()}
        self.record = self.package.parent / "release.json"
        self.record.write_text(json.dumps(self.release))
        self.record.chmod(0o600)
        identity = self.profile.stat()
        self.enrollment = self.root / "enrollment.json"
        self.enrollment.write_text(json.dumps({"profile": str(self.profile), "profile_device": identity.st_dev,
                                               "profile_inode": identity.st_ino, "policy": str(self.root / "policy")}))
        self.enrollment.chmod(0o600)
        holder_code = """
import fcntl, sys
with open(sys.argv[1], "a+b") as profile_lock:
    fcntl.lockf(profile_lock, fcntl.LOCK_EX)
    print("ready", flush=True)
    sys.stdin.buffer.read(1)
"""
        lock = self.profile / ".parentlock"
        lock.touch(mode=0o600)
        self.holder = subprocess.Popen([sys.executable, "-B", "-c", holder_code, str(lock)],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(self.stop_profile_process)
        self.assertEqual(self.holder.stdout.readline().strip(), b"ready")
        self.enterContext(patch.object(host.os, "getppid", return_value=self.holder.pid))
        self.health = self.package.parent / "health.json"
        self.health.write_text("previous receipt")
        self.health.chmod(0o600)
        self.node = self.root / "node"
        self.node.write_text("synthetic selected Node runtime")
        self.node.chmod(0o700)
        binding = self.root / "org.volparossa.peer_mail.node"
        binding.symlink_to(self.node)
        binding.with_suffix(".lock").touch(mode=0o600)
        module = self.root / host.SIGNAL_MODULE
        module.parent.mkdir(parents=True)
        module.write_bytes(b"synthetic native module identity")
        module.chmod(0o600)
        self.module = module
        self.enterContext(patch.object(host, "SENDER", self.package / "integration/peer-mail/send_selected.py"))
        self.enterContext(patch.object(host, "NODE", binding))
        self.enterContext(patch.object(host, "SIGNAL_MODULE_SHA256", hashlib.sha256(module.read_bytes()).hexdigest()))
        self.runtime = self.enterContext(patch.object(host.subprocess, "run", side_effect=self.complete_runtime_check))
        self.request = {"version": 1, "operation": host.HEALTH, "addon_version": "0.1.7"}

    def complete_runtime_check(self, *args, **kwargs):
        kwargs["stdout"].write(b"VOLPAROSSA managed Signal health 1\n")
        return subprocess.CompletedProcess(args[0], 0)

    def stop_profile_process(self):
        if self.holder.poll() is None:
            self.holder.communicate(input=b"x", timeout=5)
        else:
            self.holder.communicate(timeout=5)

    def exchange(self, request=None):
        raw = json.dumps(self.request if request is None else request).encode()
        input_stream = SimpleNamespace(buffer=io.BytesIO(struct.pack("=I", len(raw)) + raw))
        output_stream = SimpleNamespace(buffer=io.BytesIO())
        with patch.object(host.sys, "stdin", input_stream), patch.object(host.sys, "stdout", output_stream):
            previous_umask = os.umask(0o077)
            try:
                host.main()
            finally:
                os.umask(previous_umask)
        result = output_stream.buffer.getvalue()
        self.assertEqual(struct.unpack("=I", result[:4])[0], len(result) - 4)
        return json.loads(result[4:])

    def test_matching_native_request_checks_the_selected_runtime_and_publishes_private_health(self):
        with patch.dict(os.environ, {"NODE_OPTIONS": "unsafe options", "NODE_PATH": "/unsafe/modules"}):
            self.assertEqual(self.exchange(), {"status": "managed_health_passed"})
        receipt = json.loads(self.health.read_bytes())
        self.assertEqual(set(receipt), {"release_sha256", "xpi_sha256", "addon_version", "result", "checked_at_unix"})
        self.assertEqual(receipt["release_sha256"], self.release["sha256"])
        self.assertEqual(receipt["xpi_sha256"], self.release["xpi_sha256"])
        self.assertEqual(receipt["addon_version"], "0.1.7")
        self.assertEqual(receipt["result"], "passed")
        self.assertIs(type(receipt["checked_at_unix"]), int)
        self.assertGreater(receipt["checked_at_unix"], 0)
        self.assertEqual(self.health.stat().st_mode & 0o777, 0o600)
        args, kwargs = self.runtime.call_args
        self.assertEqual(args[0][0], self.node)
        self.assertEqual(args[0][-1], self.package / "integration/signal-mail/protocol.mjs")
        self.assertEqual(kwargs["env"], {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(set(self.package.parent.iterdir()), {self.package, self.record, self.health})

    def test_unsupported_health_frames_preserve_the_previous_receipt(self):
        cases = [self.request | {"addon_version": "0.1.6"}, self.request | {"message": "private content"},
                 self.request | {"version": True}, {"version": 1, "operation": host.HEALTH}]
        for request in cases:
            with self.subTest(request=request):
                self.assertEqual(self.exchange(request), {"status": "unconfirmed"})
                self.assertEqual(self.health.read_text(), "previous receipt")
        self.runtime.assert_not_called()

    def test_unidentified_release_and_changed_enrollment_preserve_the_previous_receipt(self):
        self.record.write_text(json.dumps({key: value for key, value in self.release.items() if key != "xpi_sha256"}))
        self.assertEqual(self.exchange(), {"status": "unconfirmed"})
        self.record.write_text(json.dumps(self.release))
        self.profile.rename(self.root / "old-profile")
        self.profile.mkdir(mode=0o700)
        self.assertEqual(self.exchange(), {"status": "unconfirmed"})
        self.assertEqual(self.health.read_text(), "previous receipt")
        self.runtime.assert_not_called()

    def test_wrong_installed_xpi_and_absent_native_module_publish_failed_health(self):
        self.xpi.write_bytes(b"other installed add-on")
        self.assertEqual(self.exchange(), {"status": "managed_health_failed"})
        self.assertEqual(json.loads(self.health.read_bytes())["result"], "failed")
        self.xpi.write_bytes((self.package / "volparossa-peer-draft.xpi").read_bytes())
        self.module.unlink()
        self.assertEqual(self.exchange(), {"status": "managed_health_failed"})
        self.assertEqual(json.loads(self.health.read_bytes())["result"], "failed")
        self.runtime.assert_not_called()

    def test_runtime_failure_can_recover_on_the_same_release(self):
        self.runtime.side_effect = subprocess.TimeoutExpired("selected runtime", 15)
        self.assertEqual(self.exchange(), {"status": "managed_health_failed"})
        self.assertEqual(json.loads(self.health.read_bytes())["result"], "failed")
        self.runtime.side_effect = self.complete_runtime_check
        self.assertEqual(self.exchange(), {"status": "managed_health_passed"})
        self.assertEqual(json.loads(self.health.read_bytes())["result"], "passed")

    def test_silent_successful_runtime_does_not_confirm_health(self):
        self.runtime.side_effect = None
        self.runtime.return_value = subprocess.CompletedProcess([], 0)
        self.assertEqual(self.exchange(), {"status": "managed_health_failed"})
        self.assertEqual(json.loads(self.health.read_bytes())["result"], "failed")

    def test_another_profile_process_cannot_replace_the_enrolled_health(self):
        with patch.object(host.os, "getppid", return_value=os.getpid()):
            self.assertEqual(self.exchange(), {"status": "unconfirmed"})
        self.assertEqual(self.health.read_text(), "previous receipt")
        self.runtime.assert_not_called()

    def test_a_closed_enrolled_profile_cannot_confirm_health(self):
        self.stop_profile_process()
        self.assertEqual(self.exchange(), {"status": "unconfirmed"})
        self.assertEqual(self.health.read_text(), "previous receipt")
        self.runtime.assert_not_called()

    def test_profile_exit_during_runtime_check_preserves_the_previous_receipt(self):
        def finish_after_profile_exit(*args, **kwargs):
            result = self.complete_runtime_check(*args, **kwargs)
            self.stop_profile_process()
            return result

        self.runtime.side_effect = finish_after_profile_exit
        self.assertEqual(self.exchange(), {"status": "unconfirmed"})
        self.assertEqual(self.health.read_text(), "previous receipt")

    def test_replaced_profile_lock_preserves_the_previous_receipt(self):
        def finish_after_lock_replacement(*args, **kwargs):
            result = self.complete_runtime_check(*args, **kwargs)
            lock = self.profile / ".parentlock"
            lock.unlink()
            lock.touch(mode=0o600)
            return result

        self.runtime.side_effect = finish_after_lock_replacement
        self.assertEqual(self.exchange(), {"status": "unconfirmed"})
        self.assertEqual(self.health.read_text(), "previous receipt")
