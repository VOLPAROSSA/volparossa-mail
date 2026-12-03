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
import unittest
from unittest.mock import patch

loader = importlib.util.spec_from_file_location(
    "peer_draft_host", Path(__file__).resolve().parents[1] / "integration/peer-mail/thunderbird-host.py"
)
host = importlib.util.module_from_spec(loader)
loader.loader.exec_module(host)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import peer_draft_install as installer


class PeerDraft(unittest.TestCase):
    def test_native_review_uses_pairings_and_preserves_a_retained_send_without_writing(self):
        source = b"From: Sender <sender@example.test>\r\nTo: owner@example.test\r\n\r\nDraft body.\r\n"
        with tempfile.TemporaryDirectory() as temp:
            owner = Path(temp) / "volparossa/mail"

            def preview(raw):
                payload = json.dumps({"version": 1, "operation": host.REVIEW,
                                      "message": base64.b64encode(raw).decode()}).encode()
                run = subprocess.run([sys.executable, "-I", "-B", host.__file__],
                    input=struct.pack("=I", len(payload)) + payload,
                    env=dict(os.environ, XDG_CONFIG_HOME=temp), capture_output=True, timeout=10, check=True)
                self.assertEqual(run.stderr, b"")
                (size,) = struct.unpack("=I", run.stdout[:4])
                self.assertEqual(size, len(run.stdout) - 4)
                return json.loads(run.stdout[4:])

            self.assertEqual(preview(source), {"status": "ordinary_mail_required"})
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
