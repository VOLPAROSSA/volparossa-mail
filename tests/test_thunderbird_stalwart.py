# SPDX-License-Identifier: GPL-3.0-only
"""Inert checks for the native Mail trial's inputs, boundaries and recorded evidence."""

import copy
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import smoke_thunderbird_stalwart as smoke
from thunderbird_import_ui import Marionette
from thunderbird_import_observer import EXPECTED


class Fixture(unittest.TestCase):
    def test_provision_failures_identify_the_operation_without_exporting_private_errors(self):
        private_detail = "private-password /private/path owner@private.invalid private message body"
        cases = (
            ("server-start", "server-exited", "mailbox-server-start"),
            ("x:Domain/set", "jmap-create-rejected", "mailbox-domain-create"),
            ("x:Account/set", "invalid-id", "mailbox-account-create"),
            ("session", "owner-account-binding", "mailbox-owner-session"),
            ("Mailbox/set", "jmap-method-rejected", "mailbox-create"),
            ("private-error", None, "mailbox-domain-create"),
        )
        for operation, code, phase in cases:
            with self.subTest(operation=operation), tempfile.TemporaryDirectory() as temporary:
                private = Path(temporary) / "private"

                def response(username, password, path, body=None, raw=False):
                    if body is None:
                        account = "different-account" if operation == "session" else "account"
                        return {"primaryAccounts": {smoke.server.MAIL: account}, "accounts": {account: {}}}
                    method = body["methodCalls"][0][0]
                    if operation == "private-error":
                        raise ValueError(private_detail)
                    result = {"created": {"fixture": {"id": "account"}}}
                    if method == operation:
                        if method == "x:Domain/set":
                            result = {"notCreated": {"fixture": {"type": "forbidden", "description": private_detail}}}
                        elif method == "x:Account/set":
                            result = {"created": {"fixture": {"id": "../private"}}}
                        elif method == "Mailbox/set":
                            return {"methodResponses": []}
                    return {"methodResponses": [[method, result, "fixture"]]}

                original_read = Path.read_text

                def read_text(path, *args, **kwargs):
                    return "header\n" if str(path) == "/proc/net/route" else original_read(path, *args, **kwargs)

                with (
                    patch.object(smoke, "PRIVATE", private),
                    patch.dict(smoke.os.environ),
                    patch.object(smoke.os, "geteuid", return_value=4100),
                    patch.object(smoke.os, "readlink", return_value="guest-netns"),
                    patch.object(smoke.socket, "if_nameindex", return_value=[(1, "lo")]),
                    patch.object(Path, "read_text", autospec=True, side_effect=read_text),
                    patch.object(smoke.server, "start_server", side_effect=(
                        ValueError("server-exited") if operation == "server-start" else None)),
                    patch.object(smoke.server, "http", side_effect=response),
                    patch.object(smoke.subprocess, "Popen", side_effect=AssertionError("local app execution forbidden")),
                ):
                    self.assertEqual(smoke.guest("host-netns", smtp=True, inbox=True), 1)
                receipt = json.loads((private.parent / "ui-restart.json").read_text())
                self.assertEqual(receipt["phase"], phase)
                if code is None:
                    self.assertNotIn("error_code", receipt)
                else:
                    self.assertEqual(receipt["error_code"], code)
                self.assertNotIn(private_detail, json.dumps(receipt))
                self.assertFalse(receipt["success"])
                self.assertTrue(receipt["process_groups_joined"])
                self.assertTrue(receipt["private_data_removed"])

    def test_only_owned_outputs_are_writable_to_the_guest(self):
        args = smoke.namespace(Path("/example/work"), Path("/example/runtime"), "net:[1]")
        self.assertIn("--unshare-net", args)
        self.assertIn("--unshare-pid", args)
        self.assertEqual(args.count("--bind"), 1)
        self.assertEqual(args[args.index("--bind") + 1:args.index("--bind") + 3], ["/example/work", "/opt/work"])
        self.assertNotIn("/", args)
        self.assertNotIn("/home", args)
        self.assertNotIn("/workspace", args)

    def test_smtp_variant_requires_its_own_closed_receipt_and_namespace(self):
        from stalwart_owner_smtp import MESSAGE, check_receipt
        args = smoke.namespace(Path("/example/work"), Path("/example/runtime"), "net:[1]", smtp=True)
        self.assertEqual(args[-2:], ["--inside-smtp", "net:[1]"])
        expected = {"after_thunderbird_exit": True, "recovery_admin_removed": True, "accepted_status": 250,
                    "external_recipient_status": 550, "unknown_local_recipient_status": 550,
                    "original_bytes": len(MESSAGE), "original_sha256": hashlib.sha256(MESSAGE).hexdigest(),
                    "inbox_read_after_restart": True}
        check_receipt(expected)
        for key, value in (("external_recipient_status", 250), ("inbox_read_after_restart", 1),
                           ("raw_response", "private"), ("original_bytes", 0)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                check_receipt(dict(expected, **{key: value}))
        with self.assertRaises(ValueError):
            check_receipt(None)

    def test_native_inbox_requires_the_owner_message_and_verified_tls(self):
        original = SCRIPTS.parent / "third_party/thunderbird-stalwart-owner-smtp/ui-restart.json"
        smtp = json.loads(original.read_text())
        inbox = {"implicit_tls": True, "untrusted_certificate_rejected": True, "fresh_profile": True,
                 "inbox_message_id": "after-quit@example.test", "subject_displayed": True,
                 "message_body_displayed": True}
        smoke.verified_receipt(dict(smtp, inbox=inbox), smtp=True, inbox=True)
        for change in ({"inbox_message_id": "another@example.test"}, {"message_body_displayed": False},
                       {"subject_displayed": 1}, {"untrusted_certificate_rejected": False}, {"private": "text"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                smoke.verified_receipt(dict(smtp, inbox=inbox | change), smtp=True, inbox=True)
        with self.assertRaises(ValueError):
            smoke.verified_receipt(smtp, smtp=True, inbox=True)
        args = smoke.namespace(Path("/example/work"), Path("/example/runtime"), "net:[1]", smtp=True, inbox=True)
        self.assertIn("--inside-inbox", args)
        self.assertNotIn("--inside-smtp", args)

    def test_executable_hash_and_source_match_are_checked_before_launch(self):
        with tempfile.TemporaryDirectory() as temporary:
            exe = Path(temporary) / "program"
            exe.write_bytes(b"fixture")
            exe.chmod(0o700)
            smoke.executable(exe, hashlib.sha256(b"fixture").hexdigest())
            with self.assertRaises(ValueError):
                smoke.executable(exe, "a" * 64)
            link = exe.with_name("link")
            link.symlink_to(exe)
            with self.assertRaises(ValueError):
                smoke.executable(link, hashlib.sha256(b"fixture").hexdigest())
            with patch.object(smoke, "ROOT", exe.parent), patch("subprocess.check_output", return_value=b"other"):
                with self.assertRaises(ValueError):
                    smoke.checked_source("program", "0" * 40)

    def test_marionette_rejects_truncated_and_oversize_frames(self):
        for wire in (b"4:{}", b"9999999:", b"10000000", b"x:", b""):
            with self.subTest(wire=wire), self.assertRaises(ValueError):
                Marionette(io.BytesIO(wire))

    def test_recovery_needs_one_import_one_retry_and_original_bytes_after_client_exit(self):
        receipt = {"kind": "thunderbird-stalwart-owner-restart", "phase": "complete", "success": True,
                   "version": 1, "client_exit_code": 0, "wrong_password_status": 401, "message_bytes": 313,
                   "message_sha256": hashlib.sha256(smoke.server.MESSAGE).hexdigest(), "operations": [
                       {"operation": method, "upstream_status": 200, "delivered_status": 503 if i == 4 else 200}
                       for i, method in enumerate(EXPECTED)],
                   "application": dict(thunderbird_version="157.0", build_id="20260928193122",
                       native_toolbar=True, native_file_chooser=True, metadata_retry_confirmed=True,
                       disconnected=True, temporary_extension_removed=True)}
        for name in ("original_server_readable_after_client_exit", "server_killed_and_offline", "same_sqlite_reopened",
                     "original_account_metadata_and_mime", "process_groups_joined", "private_data_removed"):
            receipt[name] = True
        smoke.verified_receipt(receipt)
        for key, bad in [("client_exit_code", False), ("unknown", "raw"), ("message_bytes", 312), ("wrong_password_status", 403),
                         ("original_server_readable_after_client_exit", False), ("same_sqlite_reopened", False),
                         ("operations", receipt["operations"] + [receipt["operations"][3]])]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                smoke.verified_receipt(dict(receipt, **{key: bad}))
        wrong = copy.deepcopy(receipt)
        wrong["operations"][4]["upstream_status"] = 503
        with self.assertRaises(ValueError):
            smoke.verified_receipt(wrong)


if __name__ == "__main__":
    unittest.main()
