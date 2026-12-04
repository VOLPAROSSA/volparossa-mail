# SPDX-License-Identifier: GPL-3.0-only

from contextlib import ExitStack, redirect_stdout
from dataclasses import asdict
import io
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mail_core_prepare as prepare
import mail_core_setup as setup


STATUS = (b"connected: false\nactive peers: 0\ncandidate pool: 0\nactive contexts: 0\n"
          b"MPTCP subflows: 0\nMPQUIC paths: 0\n")


class SharedCoreSetup(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root.chmod(0o700)

    def test_participant_never_starts_without_supported_core_and_real_desktop_bus(self) -> None:
        identity = self.root / prepare.IDENTITY_DIRECTORY
        identity.mkdir(mode=0o700)
        runtime = self.root / "runtime"
        runtime.mkdir(mode=0o700)
        existing = setup.PackageMetadata("0.1.0-3", (setup.CONTRACT,))
        with patch.object(prepare, "package_metadata", return_value=existing):
            self.assertEqual(prepare.start_participant(self.root, runtime), "core_update_needed")

        updated = setup.PackageMetadata("0.1.0-4", (setup.CONTRACT, prepare.PARTICIPANT))
        with patch.object(prepare, "package_metadata", return_value=updated):
            self.assertEqual(prepare.start_participant(self.root, runtime), "waiting_for_desktop_session")
            (runtime / "bus").touch()
            self.assertEqual(prepare.start_participant(self.root, runtime), "desktop_bus_unsafe")

    def test_participant_install_retries_only_until_a_desktop_start_is_requested(self) -> None:
        identity = self.root / prepare.IDENTITY_DIRECTORY
        identity.mkdir(mode=0o700)
        runtime = self.root / "runtime"
        runtime.mkdir(mode=0o700)

        with patch.object(prepare, "start_participant", side_effect=(
                "waiting_for_desktop_session", "service_start_requested")):
            self.assertIsNone(prepare.prepare_participant(self.root, runtime, installing=False))
            self.assertEqual(prepare.prepare_participant(self.root, runtime, installing=True),
                             "waiting_for_desktop_session")
            self.assertEqual(prepare.prepare_participant(self.root, runtime, installing=False),
                             "service_start_requested")
            self.assertIsNone(prepare.prepare_participant(self.root, runtime, installing=False))

    def test_package_contract_rejects_old_partial_and_foreign_core(self) -> None:
        rows = (
            (b"installed\tok\tamd64\t0.1.0-1\tvolparossa-core-apps (= 1)\n", None),
            (b"installed\tok\tamd64\t0.1.0\t\n", "core_contract_unsupported"),
            (b"installed\tok\tamd64\t1\tvolparossa-core-dns (= 1)\n", "core_contract_unsupported"),
            (b"installed\tok\tamd64\t1\tvolparossa-core-apps (= 1),\nvolparossa-core-dns (= 1)\n",
             "invalid_package_metadata"),
            (b"installed\tok\tamd64\t1\tvolparossa-core-apps (= 1), \xff\n", "invalid_package_metadata"),
            (b"installed\tok\tamd64\t0.1.0-2\tvolparossa-core-apps (= 2)\n", "core_contract_unsupported"),
            (b"unpacked\tok\tamd64\t0.1.0-1\tvolparossa-core-apps (= 1)\n", "core_package_incomplete"),
            (b"installed\treinstreq\tamd64\t0.1.0-1\tvolparossa-core-apps (= 1)\n", "core_package_incomplete"),
            (b"installed\tok\tarm64\t0.1.0-1\tvolparossa-core-apps (= 1)\n", "core_package_incomplete"),
        )
        for raw, reason in rows:
            with self.subTest(reason=reason, raw=raw), patch.object(
                    setup, "run_program", return_value=subprocess.CompletedProcess([], 0, raw)):
                if reason is None:
                    self.assertEqual(setup.package_metadata("volparossa").version, "0.1.0-1")
                else:
                    with self.assertRaises(setup.CoreSetupError) as error:
                        setup.package_metadata("volparossa")
                    self.assertEqual(error.exception.reason, reason)

    def test_absent_package_is_reported_as_missing(self) -> None:
        for result in (subprocess.CompletedProcess([], 1, b"", b"dpkg-query: no packages found matching volparossa\n"),
                       subprocess.CompletedProcess([], 0, b"config-files\tok\tamd64\t0.1.0-1\t\n")):
            with self.subTest(result=result), patch.object(setup, "run_program", return_value=result):
                with self.assertRaises(setup.CoreSetupError) as error:
                    setup.package_metadata("volparossa")
            self.assertEqual(error.exception.state, setup.CoreState.MISSING)

    def test_dpkg_errors_and_ambiguous_absence_fail_closed(self) -> None:
        failures = (
            subprocess.CompletedProcess([], 2, b"", b"dpkg-query: cannot read the status database\n"),
            subprocess.CompletedProcess([], 1, b"", b"unknown failure\n"),
            subprocess.CompletedProcess([], 1, b"unexpected data", b"dpkg-query: no packages found matching volparossa\n"),
        )
        for failure in failures:
            with self.subTest(failure=failure), patch.object(setup, "run_program", return_value=failure):
                with self.assertRaises(setup.CoreSetupError) as error:
                    setup.package_metadata("volparossa")
            self.assertEqual(error.exception.state, setup.CoreState.INCOMPATIBLE)

    def test_held_installed_core_is_accepted_using_dpkg_installation_fields(self) -> None:
        database = self.root / "dpkg"
        database.mkdir()
        (database / "status").write_text(
            "Package: volparossa\nStatus: hold ok installed\nPriority: optional\nSection: net\n"
            "Architecture: amd64\nVersion: 0.1.0-1\nProvides: volparossa-core-apps (= 1)\n"
            "Maintainer: VOLPAROSSA contributors\nDescription: inert package database fixture\n")
        production_run = setup.run_program

        def query_database(arguments: list[str]) -> subprocess.CompletedProcess[bytes]:
            return production_run([arguments[0], "--admindir=" + str(database), *arguments[1:]])

        with patch.object(setup, "run_program", side_effect=query_database):
            self.assertEqual(setup.package_metadata("volparossa").version, "0.1.0-1")

    def test_missing_query_executable_reports_failed_inspection(self) -> None:
        with (
            patch.object(setup.platform, "freedesktop_os_release", return_value={"ID": "debian", "VERSION_ID": "13"}),
            patch.object(setup.platform, "machine", return_value="x86_64"),
            patch.object(setup, "run_program", side_effect=FileNotFoundError("missing fixed query executable")),
        ):
            result = setup.probe()
        self.assertEqual((result.state, result.reason), (setup.CoreState.SETUP_NEEDED, "core_inspection_unavailable"))

    def test_installed_dns_package_layouts(self) -> None:
        database = self.root / "dpkg"
        info = database / "info"
        info.mkdir(parents=True)
        core = Path("/usr/bin/echo")
        worker = Path("/usr/bin/false")
        companion = "volparossa-private-dns-worker"
        production_run = setup.run_program

        def query_fixture(arguments: list[str]) -> subprocess.CompletedProcess[bytes]:
            if arguments[0] == str(setup.QUERY):
                arguments = [arguments[0], "--admindir=" + str(database), *arguments[1:]]
            return production_run(arguments)

        def package_row(name: str, version: str) -> str:
            return (f"Package: {name}\nStatus: install ok installed\nArchitecture: amd64\n"
                    f"Version: {version}\nMaintainer: fixture\nDescription: inert fixture\n")

        rows = (
            ("embedded", "volparossa-core-dns (= 1)", None, "volparossa", worker, None),
            ("foreign ownership", "volparossa-core-dns (= 1)", "1", companion, worker, "core_executable_unowned"),
            ("unowned", "volparossa-core-dns (= 1)", None, None, worker, "core_executable_unowned"),
            ("symlink", "volparossa-core-dns (= 1)", None, "volparossa", Path("/usr/bin/sh"),
             "unsafe_package_executable"),
            ("missing file", "volparossa-core-dns (= 1)", None, "volparossa",
             Path("/usr/libexec/volparossa-test-absent"), "core_companion_unavailable"),
            ("future DNS contract", "volparossa-core-dns (= 2)", "1", companion, worker, "core_contract_unsupported"),
            ("unversioned DNS contract", "volparossa-core-dns", "1", companion, worker, "core_contract_unsupported"),
            ("conflicting DNS contracts", "volparossa-core-dns (= 2), volparossa-core-dns (= 1)", "1",
             "volparossa", worker, "core_contract_unsupported"),
            ("legacy match", "", "1", companion, worker, None),
            ("legacy mismatch", "", "2", companion, worker, "core_companion_version_differs"),
            ("legacy missing", "", None, None, worker, "core_companion_unavailable"),
        )
        with (
            patch.object(setup.platform, "freedesktop_os_release", return_value={"ID": "debian", "VERSION_ID": "13"}),
            patch.object(setup.platform, "machine", return_value="x86_64"),
            patch.object(setup, "CORE", core),
            patch.object(setup, "run_program", side_effect=query_fixture),
        ):
            for case, provides, legacy_version, owner, binary, reason in rows:
                with self.subTest(case=case), patch.object(setup, "DNS_WORKER", binary):
                    status = package_row("volparossa", "1") + "Provides: volparossa-core-apps (= 1)"
                    status += (", " + provides if provides else "") + "\n"
                    if legacy_version:
                        status += "\n" + package_row(companion, legacy_version)
                    (database / "status").write_text(status)
                    (info / "volparossa.list").write_text(f"{core}\n" + (f"{binary}\n" if owner == "volparossa" else ""))
                    (info / (companion + ".list")).write_text(f"{binary}\n" if owner == companion else "")
                    if reason is None:
                        self.assertEqual(setup.installed_core(), "1")
                    else:
                        with self.assertRaises(setup.CoreSetupError) as error:
                            setup.installed_core()
                        self.assertEqual((error.exception.state, error.exception.reason),
                                         (setup.CoreState.INCOMPATIBLE, reason))

    def test_missing_mailbox_commands_refuse_the_package_before_attachment(self) -> None:
        outputs = [subprocess.CompletedProcess([], 0, b"volparossa: /usr/bin/volparossa\n"),
                   subprocess.CompletedProcess([], 1, b"")]
        with (
            patch.object(setup.platform, "freedesktop_os_release", return_value={"ID": "debian", "VERSION_ID": "13"}),
            patch.object(setup.platform, "machine", return_value="x86_64"),
            patch.object(setup, "package_metadata", return_value=setup.PackageMetadata("0.1.0-1", (setup.CONTRACT,))),
            patch.object(setup, "trusted_program"),
            patch.object(setup, "run_program", side_effect=outputs),
        ):
            with self.assertRaises(setup.CoreSetupError) as error:
                setup.installed_core()
        self.assertEqual(error.exception.reason, "mailbox_commands_unsupported")

    def test_foreign_writable_and_linked_package_paths_are_refused(self) -> None:
        directories = {path: SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
                       for path in setup.CORE.parents}
        binary = SimpleNamespace(st_mode=stat.S_IFREG | 0o755, st_uid=0, st_nlink=1)
        overrides = (
            {setup.CORE: SimpleNamespace(st_mode=stat.S_IFREG | 0o755, st_uid=123, st_nlink=1)},
            {setup.CORE: SimpleNamespace(st_mode=stat.S_IFREG | 0o775, st_uid=0, st_nlink=1)},
            {setup.CORE: SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_uid=0, st_nlink=1)},
            {setup.CORE.parent: SimpleNamespace(st_mode=stat.S_IFDIR | 0o775, st_uid=0)},
        )
        for changed in overrides:
            metadata = directories | {setup.CORE: binary} | changed
            with (
                self.subTest(changed=changed),
                patch.object(Path, "lstat", autospec=True, side_effect=metadata.__getitem__),
                patch.object(setup.os, "access", return_value=True),
            ):
                with self.assertRaises(setup.CoreSetupError):
                    setup.trusted_program(setup.CORE)

    def probe_fixture(self, response: bytes = STATUS) -> ExitStack:
        stack = ExitStack()
        stack.enter_context(patch.object(setup, "installed_core", return_value="0.1.0-1"))
        stack.enter_context(patch.object(setup.grp, "getgrnam", return_value=SimpleNamespace(gr_gid=123)))
        stack.enter_context(patch.object(setup.os, "getgroups", return_value=[123]))
        stack.enter_context(patch.object(setup, "uses_packaged_control_socket", return_value=True))
        stack.enter_context(patch.object(setup, "run_program", return_value=subprocess.CompletedProcess([], 0, response)))
        return stack

    def test_reachable_core_reports_overlay_readiness_separately(self) -> None:
        for connected in (False, True):
            raw = STATUS.replace(b"connected: false", b"connected: true") if connected else STATUS
            with self.subTest(connected=connected), self.probe_fixture(raw):
                result = setup.probe()
            self.assertEqual(result.state, setup.CoreState.CONNECTED)
            self.assertEqual(result.network_connected, connected)

    def test_probe_preserves_access_service_and_protocol_failures(self) -> None:
        rows = (
            ("getgroups", [], setup.CoreState.ACCESS_NEEDED, "operator_session_access_needed"),
            ("uses_packaged_control_socket", False, setup.CoreState.SERVICE_NEEDED, "core_service_unavailable"),
            ("run_program", subprocess.CompletedProcess([], 1, b""), setup.CoreState.SERVICE_NEEDED,
             "core_status_unavailable"),
            ("run_program", subprocess.CompletedProcess([], 0, b"unexpected status"), setup.CoreState.INCOMPATIBLE,
             "core_status_unsupported"),
        )
        for name, value, state, reason in rows:
            target = setup.os if name == "getgroups" else setup
            with self.subTest(reason=reason), self.probe_fixture(), patch.object(target, name, return_value=value):
                result = setup.probe()
            self.assertEqual((result.state, result.reason), (state, reason))

    def selection(self) -> setup.MailCoreConfig:
        identity, passphrase = self.root / "identity.key", self.root / "passphrase"
        for path in (identity, passphrase):
            path.write_bytes(b"synthetic owner-private fixture")
            path.chmod(0o600)
        return setup.MailCoreConfig(self.root / "core.json", identity, passphrase)

    def test_attach_publishes_private_existing_mail_schema_and_is_idempotent(self) -> None:
        selection = self.selection()
        with self.probe_fixture():
            result = setup.attach(selection)
            first = selection.config.read_bytes()
            repeated = setup.attach(selection)
        self.assertEqual(result.state, setup.CoreState.CONNECTED)
        self.assertEqual(repeated, result)
        self.assertEqual(selection.config.read_bytes(), first)
        self.assertEqual(stat.S_IMODE(selection.config.stat().st_mode), 0o600)
        self.assertEqual(json.loads(first), {"executable": "/usr/bin/volparossa",
                                          "socket": "/run/volparossa/control/agent.sock",
                                          "identity": str(selection.identity), "passphrase": str(selection.passphrase)})

    def test_failed_probe_never_creates_app_configuration(self) -> None:
        selection = self.selection()
        with patch.object(setup, "probe", return_value=setup.CoreReport(setup.CoreState.MISSING, "core_package_missing")):
            result = setup.attach(selection)
        self.assertEqual(result.state, setup.CoreState.MISSING)
        self.assertFalse(selection.config.exists())

    def test_attach_preserves_existing_different_configuration(self) -> None:
        selection = self.selection()
        selection.config.write_bytes(b"previous owner configuration")
        selection.config.chmod(0o600)
        with self.probe_fixture():
            result = setup.attach(selection)
        self.assertEqual(result.reason, "config_already_exists")
        self.assertEqual(selection.config.read_bytes(), b"previous owner configuration")

    def test_attachment_refuses_a_record_larger_than_pairing_can_read(self) -> None:
        private = self.root
        for _ in range(10):
            private /= "é" * 100
            private.mkdir(mode=0o700)
        identity, passphrase = private / "identity.key", private / "passphrase"
        for path in (identity, passphrase):
            path.write_bytes(b"synthetic owner-private fixture")
            path.chmod(0o600)
        selection = setup.MailCoreConfig(self.root / "core.json", identity, passphrase)
        with self.probe_fixture():
            result = setup.attach(selection)
        self.assertEqual(result.reason, "mail_config_too_large")
        self.assertFalse(selection.config.exists())

    def test_unsafe_credential_and_config_links_are_refused(self) -> None:
        selection = self.selection()
        selection.identity.chmod(0o644)
        with self.probe_fixture():
            result = setup.attach(selection)
        self.assertEqual(result.reason, "credential_file_unsafe")
        self.assertFalse(selection.config.exists())
        selection.identity.chmod(0o600)
        target = self.root / "target"
        target.write_bytes(b"preserve")
        selection.config.symlink_to(target)
        with self.probe_fixture():
            result = setup.attach(selection)
        self.assertEqual(result.reason, "config_path_unsafe")
        self.assertEqual(target.read_bytes(), b"preserve")

    def test_status_cli_returns_only_closed_report(self) -> None:
        output = io.StringIO()
        expected = setup.CoreReport(setup.CoreState.ACCESS_NEEDED, "operator_session_access_needed", "0.1.0-1")
        with (
            patch.object(sys, "argv", ["mail_core_setup.py", "status"]),
            patch.object(setup.os, "getuid", return_value=123),
            patch.object(setup.os, "geteuid", return_value=123),
            patch.object(setup, "probe", return_value=expected),
            patch.object(setup.os, "umask"),
            redirect_stdout(output),
        ):
            result = setup.main()
        self.assertEqual(result, 1)
        self.assertEqual(json.loads(output.getvalue()), asdict(expected))


if __name__ == "__main__":
    unittest.main()
