"""Pure fixture contracts; no server execution, network, namespaces or installs."""
# SPDX-License-Identifier: GPL-3.0-only

import ast
from contextlib import nullcontext
from pathlib import Path
import runpy
import subprocess
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, call, patch

import owner_gateway_postfix as gateway

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import smoke_stalwart as smoke


class StalwartSmokeTests(unittest.TestCase):
    def test_current_management_schema_is_map_shaped_and_owner_limited(self):
        value = smoke.account_object('domain-id', 'synthetic-test-password')
        self.assertEqual(value['@type'], 'User')
        self.assertEqual(value['credentials'], {'0': {'@type': 'Password',
            'secret': 'synthetic-test-password'}})
        self.assertEqual(value['permissions']['@type'], 'Replace')
        self.assertEqual(set(value['permissions']['enabledPermissions']), set(smoke.PERMISSIONS))
        self.assertNotIn('emailSend', smoke.PERMISSIONS)
        self.assertFalse(any(p.startswith('sys') for p in smoke.PERMISSIONS))

    def test_namespace_cannot_use_host_network_or_writable_source(self):
        args = SimpleNamespace(binary=Path('/pinned/stalwart'), node=Path('/pinned/node'), crash_recovery=False)
        with patch.object(smoke.os, 'getuid', return_value=4100), \
             patch.object(smoke.os, 'getgid', return_value=4200):
            command = smoke.command(args, Path('/fresh/fixture'), 'net:[123]')
            args.crash_recovery = True
            recovery = smoke.command(args, Path('/fresh/fixture'), 'net:[123]')
        for flag in ('--unshare-net', '--unshare-user', '--unshare-pid', '--clearenv'):
            self.assertIn(flag, command)
        self.assertEqual(command.count('--bind'), 1)
        self.assertEqual(command[command.index('--bind') + 1:command.index('--bind') + 3],
                         ['/fresh/fixture', '/opt/work'])
        for hidden in ('/home', '/root', '/run', '/media'):
            self.assertIn(['--tmpfs', hidden], [command[i:i+2] for i in range(len(command)-1)])
        self.assertNotIn('HOME', command)
        self.assertEqual(command[-2:], ['--inside', 'net:[123]'])
        self.assertEqual(recovery[:-2], command[:-2])
        self.assertEqual(recovery[-2:], ['--inside-crash-recovery', 'net:[123]'])

    def test_real_extension_driver_never_injects_fetch_or_claims_sending(self):
        self.assertIn('new StalwartAccount(config)', smoke.NODE_DRIVER)
        self.assertNotIn('fetcher:', smoke.NODE_DRIVER)
        self.assertIn('await account.importMessage', smoke.NODE_DRIVER)
        self.assertIn('await account.mailboxes', smoke.NODE_DRIVER)
        self.assertIn('message_sent: false', smoke.NODE_DRIVER)
        self.assertIn('finally { account.disconnect(); }', smoke.NODE_DRIVER)
        self.assertIn('volparossa.test', smoke.MESSAGE.decode())

    def test_jmap_create_rejections_are_not_success(self):
        self.assertEqual(smoke.created({'created': {'x': {'id': 'a_b-3'}}}, 'x'), 'a_b-3')
        for response in ({'notCreated': {'x': {'type': 'forbidden'}}},
                         {'created': {'x': {'id': '../../escape'}}},
                         {'created': {'y': {'id': 'ok'}}}):
            with self.assertRaises(ValueError):
                smoke.created(response, 'x')

    def test_fixture_has_no_install_download_or_host_network_mutation(self):
        source = (ROOT / 'scripts/smoke_stalwart.py').read_text()
        ast.parse(source)
        for forbidden in ('apt-get', 'ip route', 'nft ', 'sysctl', 'curl ', 'pip install'):
            self.assertNotIn(forbidden, source)
        self.assertIn("'host-netns-refused'", source)
        self.assertIn("'non-loopback-interface-refused'", source)

    def test_server_error_metadata_is_closed_and_drops_descriptions(self):
        error = smoke.JmapRejected('jmap-create-rejected', {'type': 'invalidProperties',
            'properties': ['name', 'private-unknown'], 'description': 'secret password here'})
        self.assertEqual(error.diagnostic, {'type': 'invalidProperties', 'properties': ['name']})
        self.assertNotIn('secret', str(error.diagnostic))

    def test_gateway_failure_projection_excludes_unexpected_initializer_and_loader_output(self):
        classify = gateway.owner_setup_error
        self.assertEqual(classify(b"Mailbox initialization failed (Stalwart did not shut down cleanly (exit status -2))\n"),
                         ("owner_setup_server_shutdown_failed", -2))
        self.assertEqual(classify(b"Mailbox initialization failed (Stalwart stopped during initialization (exit status 23))\n"),
                         ("owner_setup_server_exited", 23))
        for invalid in (b"secret output", b"Mailbox initialization failed (secret output)\n",
                        b"Mailbox initialization failed (PermissionError)\nextra output\n",
                        b"Mailbox initialization failed (Stalwart stopped during initialization (exit status 999))\n"):
            self.assertEqual(classify(invalid), ("owner_setup_unclassified", None))
        loader = SimpleNamespace(returncode=0, stdout=(
            b"\tlibexample.so.1 => not found\n"
            b"\tlibresolved.so.1 => /private/path (0x1234)\n"
            b"\t/private/secret => not found\n"))
        owner = SimpleNamespace(pw_uid=4100, pw_gid=4200)
        with patch.object(gateway.pwd, "getpwnam", return_value=owner), \
                patch.object(gateway.subprocess, "run", return_value=loader) as trace:
            self.assertEqual(gateway.missing_stalwart_libraries(), ["libexample.so.1"])
            self.assertEqual(trace.call_args.kwargs["user"], owner.pw_uid)
            self.assertEqual(trace.call_args.kwargs["group"], owner.pw_gid)
            loader.stdout = b"x" * 16385
            self.assertIsNone(gateway.missing_stalwart_libraries())

    def test_owner_setup_preserves_primary_error_and_checks_successful_setup_shutdown(self):
        setup = runpy.run_path(str(ROOT / "packaging/systemd/initialize-owner.py"))["server"]
        globals_ = setup.__wrapped__.__globals__
        process = Mock(returncode=23)
        process.poll.return_value = 23
        with patch.object(globals_["subprocess"], "Popen", return_value=nullcontext(process)):
            with self.assertRaisesRegex(ValueError, r"stopped during initialization \(exit status 23\)"):
                with setup(Path("/fixture"), "volparossa.test", "owner", "synthetic-password"):
                    self.fail("exited service reported ready")
        process.wait.assert_called_once_with(timeout=20)

        process = Mock(returncode=-2)
        process.poll.return_value = None
        with patch.object(globals_["subprocess"], "Popen", return_value=nullcontext(process)), \
                patch.dict(globals_, request=Mock(return_value={})):
            with self.assertRaisesRegex(ValueError, "primary request failed"):
                with setup(Path("/fixture"), "volparossa.test", "owner", "synthetic-password"):
                    raise ValueError("primary request failed")
            with self.assertRaisesRegex(ValueError, r"did not shut down cleanly \(exit status -2\)"):
                with setup(Path("/fixture"), "volparossa.test", "owner", "synthetic-password"):
                    pass

    def test_gateway_startup_probe_classifies_empty_system_trust_without_exporting_stderr(self):
        owner = SimpleNamespace(pw_uid=42, pw_gid=43)
        result = SimpleNamespace(returncode=101, stderr=(
            b"Failed to load the platform certificate verifier: No CA certificates were loaded from the system"))
        with patch.object(gateway.subprocess, "run", return_value=result) as run:
            with self.assertRaisesRegex(gateway.TrialFailure, "^owner_startup_system_trust_empty$") as failure:
                gateway.check_stalwart_startup(owner)
            self.assertEqual(failure.exception.owner_exit_status, 101)
            self.assertEqual(run.call_args.args[0], [gateway.LIB / "stalwart", "--version"])
            self.assertEqual((run.call_args.kwargs["user"], run.call_args.kwargs["group"]), (42, 43))
            self.assertEqual(run.call_args.kwargs["env"], {"PATH": "/usr/bin:/bin", "LC_ALL": "C"})
            result.stderr = b"PRIVATE detail"
            with self.assertRaisesRegex(gateway.TrialFailure, "^owner_startup_probe_failed$"):
                gateway.check_stalwart_startup(owner)
            result.returncode = 0
            gateway.check_stalwart_startup(owner)

    def test_owner_setup_kills_timed_out_server_and_preserves_primary_error(self):
        setup = runpy.run_path(str(ROOT / "packaging/systemd/initialize-owner.py"))["server"]
        globals_ = setup.__wrapped__.__globals__
        for error, expected in (
            (ValueError("primary request failed"), "primary request failed"),
            (None, "did not finish writing the mailbox"),
        ):
            with self.subTest(expected=expected):
                process = Mock(returncode=-9)
                process.poll.return_value = None
                process.wait.side_effect = [subprocess.TimeoutExpired("stalwart", 20), -9]
                body = Mock(side_effect=error)
                with patch.object(globals_["subprocess"], "Popen", return_value=nullcontext(process)), \
                        patch.dict(globals_, request=Mock(return_value={})):
                    with self.assertRaisesRegex(ValueError, expected):
                        with setup(Path("/fixture"), "volparossa.test", "owner", "synthetic-password"):
                            body()
                process.kill.assert_called_once_with()
                self.assertEqual(process.wait.call_args_list, [call(timeout=20), call()])


if __name__ == '__main__':
    unittest.main()
