# SPDX-License-Identifier: GPL-3.0-only

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import select
import socket
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import mail_update_tick as scheduled
import mail_core_socket


class ScheduledTick(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.managed = self.root / "managed"
        self.managed.mkdir(mode=0o700)
        self.runtime = self.root / "runtime"
        self.state = self.root / "state"
        core = self.root / "core"
        core.write_text("#!/bin/sh\nexit 91\n")
        core.chmod(0o700)
        self.bootstrap_path = self.root / "root.json"
        self.bootstrap_path.write_text("synthetic root, unused by scheduler unit tests")
        self.bootstrap_path.chmod(0o644)
        self.values = dict(trusted_root=str(self.bootstrap_path), state=str(self.state), managed_root=str(self.managed),
                           core_cli=str(core), control_socket=str(self.root / "core.sock"), publisher_key="b" * 64,
                           min_feed_revision=4, core_revision="a" * 40, min_sequence=2)
        self.config = self.root / "update.json"
        self.config.write_text(json.dumps(self.values))
        self.config.chmod(0o600)

    def invoke(self):
        output = io.StringIO()
        argv = ["mail_update_tick.py", "--config", str(self.config), "--runtime-directory", str(self.runtime)]
        previous_umask = os.umask(0o077)
        try:
            with patch.object(sys, "argv", argv), redirect_stdout(output):
                result = scheduled.main()
        finally:
            os.umask(previous_umask)
        return result, json.loads(output.getvalue())

    def test_explicit_cli_defers_paused_installation_without_using_core(self):
        (self.managed / "paused").touch(mode=0o600)
        result = subprocess.run([sys.executable, "-I", "-B", scheduled.__file__, "--config", self.config,
                                 "--runtime-directory", self.runtime], capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(json.loads(result.stdout), {"state": "deferred", "reason": "paused"})
        self.assertEqual(json.loads((self.state / "last-attempt.json").read_bytes()), json.loads(result.stdout))
        self.assertEqual(list(self.runtime.iterdir()), [])

    def test_each_tick_uses_a_fresh_core_cache_and_keeps_permanent_tuf_state(self):
        caches = []

        def stage(root, feed, state, revision, minimum, **options):
            self.assertEqual((root, state, revision, minimum), (self.bootstrap_path, self.state, "a" * 40, 2))
            self.assertEqual(options, {"managed": self.managed, "scheduled": True})
            self.assertIsInstance(feed, scheduled.PeerFeed)
            self.assertEqual((feed.core, feed.control, feed.publisher, feed.min_revision),
                             (Path(self.values["core_cli"]), Path(self.values["control_socket"]), "b" * 64, 4))
            self.assertFalse(feed.reuse_cache)
            self.assertTrue(feed.cache.is_relative_to(self.runtime))
            self.assertFalse(feed.cache.exists())
            feed.cache.mkdir(mode=0o700)
            (feed.cache / "downloaded-fragment").write_bytes(b"disposable cached feed")
            caches.append(feed.cache)
            return {"sha256": "c" * 64}

        with patch.object(scheduled, "stage_update", side_effect=stage):
            self.assertEqual(self.invoke(), (0, {"state": "selected", "sha256": "c" * 64}))
            trust = self.state / "existing-trust-counter"
            trust.write_text("keep this counter")
            self.assertEqual(self.invoke(), (0, {"state": "selected", "sha256": "c" * 64}))
        self.assertNotEqual(caches[0], caches[1])
        self.assertTrue(all(not path.exists() for path in caches))
        self.assertEqual(list(self.runtime.iterdir()), [])
        self.assertEqual(trust.read_text(), "keep this counter")
        self.assertEqual((self.state / "last-attempt.json").stat().st_mode & 0o777, 0o600)

    def test_product_deferrals_publish_only_the_bounded_reason(self):
        for reason in scheduled.DEFERRED_REASONS:
            with self.subTest(reason=reason):
                refusal = scheduled.ManagedSelectionDeferred(reason, "private path and publisher diagnostics")
                with patch.object(scheduled, "stage_update", side_effect=refusal):
                    result = self.invoke()
                self.assertEqual(result, (0, {"state": "deferred", "reason": reason}))
                self.assertEqual(json.loads((self.state / "last-attempt.json").read_bytes()), result[1])
                self.assertEqual(list(self.runtime.iterdir()), [])

    def test_invalid_or_failed_update_does_not_log_private_error_content(self):
        failures = (ValueError("secret release path"), scheduled.exceptions.RepositoryError("secret signer detail"),
                    scheduled.ManagedSelectionDeferred("unknown secret reason", "secret fallback"))
        for failure in failures:
            with self.subTest(failure=type(failure).__name__):
                with patch.object(scheduled, "stage_update", side_effect=failure):
                    self.assertEqual(self.invoke(), (1, {"state": "failed"}))
                self.assertEqual(json.loads((self.state / "last-attempt.json").read_bytes()), {"state": "failed"})
                self.assertEqual(list(self.runtime.iterdir()), [])

    def test_configuration_rejects_unknown_duplicate_unsafe_and_noncanonical_values(self):
        cases = (self.values | {"fallback_url": "https://unapproved.invalid"},
                 self.values | {"min_sequence": True}, self.values | {"min_feed_revision": 0},
                 self.values | {"publisher_key": "A" * 64}, self.values | {"core_revision": "short"},
                 self.values | {"state": str(self.root / ".." / self.root.name / "state")})
        for values in cases:
            with self.subTest(fields=sorted(values)):
                self.config.write_text(json.dumps(values))
                self.assertEqual(self.invoke(), (1, {"state": "failed"}))
        self.config.write_text(json.dumps(self.values)[:-1] + ', "min_sequence": 3}')
        self.assertEqual(self.invoke(), (1, {"state": "failed"}))
        self.config.write_text(json.dumps(self.values))
        self.config.chmod(0o644)
        self.assertEqual(self.invoke(), (1, {"state": "failed"}))
        self.assertFalse(self.state.exists())

    def test_overlapping_state_or_runtime_is_refused_before_transport(self):
        config = scheduled.read_config(self.config)
        with patch.object(scheduled, "stage_update") as stage:
            for runtime in (self.state, self.managed / "runtime", self.root):
                with self.subTest(runtime=runtime):
                    with self.assertRaises(ValueError):
                        scheduled.tick(config, runtime)
            stage.assert_not_called()

    def test_oversized_configuration_and_wrong_existing_socket_stop_before_transport(self):
        self.config.write_bytes(b" " * (16 * 1024 + 1))
        with patch.object(scheduled, "stage_update") as stage:
            self.assertEqual(self.invoke(), (1, {"state": "failed"}))
            self.config.write_text(json.dumps(self.values))
            Path(self.values["control_socket"]).write_text("a regular file cannot act as Core")
            self.assertEqual(self.invoke(), (1, {"state": "failed"}))
            stage.assert_not_called()
        self.assertEqual(json.loads((self.state / "last-attempt.json").read_bytes()), {"state": "failed"})

    def test_owner_private_unix_socket_is_accepted(self):
        path = self.root / "core.sock"
        with socket.socket(socket.AF_UNIX) as control:
            control.bind(str(path))
            path.chmod(0o600)
            self.assertFalse(scheduled.uses_packaged_control_socket(path))
            path.chmod(0o666)
            with self.assertRaises(ValueError):
                scheduled.uses_packaged_control_socket(path)

    def test_only_the_packaged_agent_with_operator_access_and_protected_parents_is_accepted(self):
        agent, operators = 321, 322
        path = Path("/run/volparossa/control/agent.sock")

        def metadata(mode, uid=0, gid=0):
            return SimpleNamespace(st_mode=mode, st_uid=uid, st_gid=gid)

        installed = {
            Path("/"): metadata(stat.S_IFDIR | 0o755),
            Path("/run"): metadata(stat.S_IFDIR | 0o755),
            path.parent.parent: metadata(stat.S_IFDIR | 0o750, 0, agent),
            path.parent: metadata(stat.S_IFDIR | 0o750, agent, operators),
            path: metadata(stat.S_IFSOCK | 0o660, agent, operators),
        }
        cases = (
            ("packaged", {}, [operators], 500, True),
            ("agent-owned protected ancestor", {path.parent.parent: metadata(stat.S_IFDIR | 0o750, agent, agent)},
             [operators], 500, True),
            ("primary operator group", {}, [], operators, True),
            ("no operator membership", {}, [], 500, False),
            ("unexpected socket owner", {path: metadata(stat.S_IFSOCK | 0o660, 350, operators)},
             [operators], 500, False),
            ("unexpected socket group", {path: metadata(stat.S_IFSOCK | 0o660, agent, 350)},
             [operators], 500, False),
            ("group can replace the socket", {path.parent: metadata(stat.S_IFDIR | 0o770, agent, operators)},
             [operators], 500, False),
            ("different parent group", {path.parent: metadata(stat.S_IFDIR | 0o750, agent, 350)},
             [operators], 500, False),
            ("writable ancestor", {Path("/run"): metadata(stat.S_IFDIR | 0o775)}, [operators], 500, False),
            ("foreign-owned ancestor", {Path("/run"): metadata(stat.S_IFDIR | 0o755, 350)}, [operators], 500, False),
            ("linked ancestor", {Path("/run"): metadata(stat.S_IFLNK | 0o777)}, [operators], 500, False),
        )
        for label, overrides, groups, primary, accepted in cases:
            with (
                self.subTest(case=label),
                patch.object(Path, "lstat", autospec=True, side_effect=(installed | overrides).__getitem__),
                patch.object(mail_core_socket.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=agent)),
                patch.object(mail_core_socket.grp, "getgrnam", return_value=SimpleNamespace(gr_gid=operators)),
                patch.object(os, "getuid", return_value=500),
                patch.object(os, "getegid", return_value=primary),
                patch.object(os, "getgroups", return_value=groups),
            ):
                if accepted:
                    self.assertTrue(scheduled.uses_packaged_control_socket(path))
                else:
                    with self.assertRaises(ValueError):
                        scheduled.uses_packaged_control_socket(path)

    def test_scheduled_system_socket_uses_no_owner_cache_path(self):
        config = scheduled.read_config(self.config)
        with patch.object(scheduled, "uses_packaged_control_socket", return_value=True), \
                patch.object(scheduled, "stage_update", return_value={"sha256": "c" * 64}) as stage:
            self.assertEqual(scheduled.tick(config, self.runtime), {"state": "selected", "sha256": "c" * 64})
        peer = stage.call_args.args[1]
        self.assertIsNone(peer.cache)
        self.assertFalse(peer.reuse_cache)

    def test_concurrent_tick_does_not_fetch_or_overwrite_the_running_attempt(self):
        self.state.mkdir(mode=0o700)
        previous = self.state / "last-attempt.json"
        previous.write_text("existing attempt status")
        previous.chmod(0o600)
        lock = self.managed / "schedule.lock"
        lock.touch(mode=0o600)
        holder = ("import fcntl,sys\n"
                  "with open(sys.argv[1], 'r+b') as lock:\n"
                  " fcntl.flock(lock, fcntl.LOCK_EX)\n"
                  " print('ready', flush=True)\n"
                  " sys.stdin.buffer.read(1)\n")
        with subprocess.Popen([sys.executable, "-B", "-c", holder, str(lock)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
            try:
                self.assertTrue(select.select([process.stdout], [], [], 5)[0])
                self.assertEqual(process.stdout.readline().strip(), b"ready")
                with patch.object(scheduled, "stage_update") as stage:
                    self.assertEqual(self.invoke(), (0, {"state": "deferred", "reason": "tick_busy"}))
                    stage.assert_not_called()
                self.assertEqual(previous.read_text(), "existing attempt status")
            finally:
                process.communicate(input=b"x", timeout=5)

    def test_status_write_failure_returns_only_failed_and_preserves_previous_status(self):
        self.state.mkdir(mode=0o700)
        previous = self.state / "last-attempt.json"
        previous.write_text("existing attempt status")
        with patch.object(scheduled, "stage_update", return_value={"sha256": "c" * 64}), \
                patch.object(scheduled, "write_record", side_effect=OSError("secret filesystem path")):
            self.assertEqual(self.invoke(), (1, {"state": "failed"}))
        self.assertEqual(previous.read_text(), "existing attempt status")
        self.assertEqual(list(self.runtime.iterdir()), [])
