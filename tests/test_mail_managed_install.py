# SPDX-License-Identifier: GPL-3.0-only

from contextlib import ExitStack
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mail_managed_install as managed
import peer_draft_install as installer


class ManagedFixture:
    def __init__(self, lifetime: ExitStack):
        work = Path(lifetime.enter_context(tempfile.TemporaryDirectory()))
        self.root, self.profile, self.home = (work / name for name in ("managed", "profile", "home"))
        for directory in (self.root, self.profile, self.home):
            directory.mkdir(mode=0o700)
        lifetime.enter_context(patch.dict("os.environ", {"HOME": str(self.home)}))
        self.policy = work / "policies.json"
        self.current = self.root / "current/package"
        self.archive = work / "state/bundle.tar.gz"
        self.archive.parent.mkdir(mode=0o700)
        installer.bundle(self.archive)
        contents = self.archive.read_bytes()
        self.release = {"sequence": 2, "source_revision": "a" * 40, "core_revision": "b" * 40, "managed_protocol": 1,
                        "length": len(contents), "sha256": hashlib.sha256(contents).hexdigest()}
        self.prepared = work / "state/packages" / self.release["sha256"]
        installer.prepare_verified_bundle(self.archive, self.prepared, self.release["sha256"], self.release["length"])
        self.current.parent.mkdir(mode=0o700)
        shutil.copytree(self.prepared, self.current)
        (self.current / installer.XPI_NAME).unlink()
        with zipfile.ZipFile(self.prepared / installer.XPI_NAME) as new, \
                zipfile.ZipFile(self.current / installer.XPI_NAME, "x") as old:
            for name in new.namelist():
                data = new.read(name)
                if name == "manifest.json":
                    info = json.loads(data)
                    info["version"] = "0.1.5"
                    data = json.dumps(info).encode()
                old.writestr(name, data)
        self.before = (self.current / installer.XPI_NAME).read_bytes()
        self.after = (self.prepared / installer.XPI_NAME).read_bytes()
        self.addon_version = installer.check_update_xpi(self.after)
        self.xpi_sha256 = hashlib.sha256(self.after).hexdigest()
        self.policy.write_text(json.dumps({"policies": {"ExtensionSettings": {installer.ADDON_ID: {
            "installation_mode": "normal_installed",
            "install_url": (self.current / installer.XPI_NAME).as_uri(),
            "updates_disabled": True,
        }}}}))
        self.policy.chmod(0o600)
        module = self.root / managed.SIGNAL_MODULE
        module.parent.mkdir(parents=True)
        module.write_bytes(b"synthetic Signal runtime identity")
        module.chmod(0o600)
        lifetime.enter_context(patch.object(managed, "SIGNAL_MODULE_SHA256", hashlib.sha256(module.read_bytes()).hexdigest()))
        with patch.object(installer, "HOST", self.current / installer.HOST_MEMBER):
            self.registration = installer.register(Path(sys.executable))
        self.original_registration = self.registration.read_bytes()
        managed.enroll(self.root, self.profile, self.policy)

    def activate(self):
        managed.activate_verified_bundle(
            self.root, self.archive, self.prepared, self.release,
        )


class ManagedMail(unittest.TestCase):
    def setUp(self):
        self.fixture = ManagedFixture(self.enterContext(ExitStack()))

    def test_selects_both_files_and_retains_previous_package_on_retry(self):
        exchange = managed.exchange

        def finish_then_interrupt(first, second):
            exchange(first, second)
            raise OSError("interrupted after exchange")

        with patch.object(managed, "exchange", side_effect=finish_then_interrupt):
            with self.assertRaisesRegex(OSError, "interrupted after exchange"):
                self.fixture.activate()
        self.fixture.activate()
        self.assertEqual((self.fixture.current / installer.XPI_NAME).read_bytes(), self.fixture.after)
        retained = self.fixture.root / ("previous-for-" + self.fixture.release["sha256"]) / "package"
        self.assertEqual((retained / installer.XPI_NAME).read_bytes(), self.fixture.before)
        self.assertEqual(self.fixture.registration.read_bytes(), self.fixture.original_registration)
        active = json.loads((self.fixture.current.parent / managed.RECORD).read_bytes())
        self.assertEqual(active, {**self.fixture.release, "addon_version": self.fixture.addon_version,
                                  "xpi_sha256": self.fixture.xpi_sha256})

    def test_interrupted_exchange_can_be_retried_without_replacing_the_old_package_early(self):
        with patch.object(managed, "exchange", side_effect=OSError("interrupted switch")):
            with self.assertRaisesRegex(OSError, "interrupted switch"):
                self.fixture.activate()
        self.assertEqual((self.fixture.current / installer.XPI_NAME).read_bytes(), self.fixture.before)
        self.assertFalse((self.fixture.current.parent / managed.RECORD).exists())
        self.fixture.activate()
        self.assertEqual((self.fixture.current / installer.XPI_NAME).read_bytes(), self.fixture.after)

    def test_profile_lock_replacement_refuses_exchange(self):
        write_record = managed.write_record
        lock = self.fixture.profile / ".parentlock"

        def finish_preparation_and_replace_lock(*args, **kwargs):
            write_record(*args, **kwargs)
            lock.unlink()
            lock.touch(mode=0o600)

        with patch.object(managed, "write_record", side_effect=finish_preparation_and_replace_lock):
            with self.assertRaisesRegex(ValueError, "profile lock was replaced"):
                self.fixture.activate()
        self.assertEqual((self.fixture.current / installer.XPI_NAME).read_bytes(), self.fixture.before)
        self.assertFalse((self.fixture.current.parent / managed.RECORD).exists())
        self.fixture.activate()
        self.assertEqual((self.fixture.current / installer.XPI_NAME).read_bytes(), self.fixture.after)

    def test_pause_and_live_profile_lock_refuse_selection(self):
        pause = self.fixture.root / "paused"
        pause.touch()
        with self.assertRaisesRegex(ValueError, "paused"):
            self.fixture.activate()
        pause.unlink()
        hold = """
import fcntl, sys
with open(sys.argv[1], "w") as lock:
    fcntl.lockf(lock, fcntl.LOCK_EX)
    print("ready", flush=True)
    sys.stdin.buffer.read(1)
"""
        with subprocess.Popen([sys.executable, "-B", "-c", hold, str(self.fixture.profile / ".parentlock")],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
            try:
                self.assertEqual(process.stdout.readline().strip(), b"ready")
                other = self.fixture.profile.parent / "other-profile"
                other.mkdir(mode=0o700)
                with self.assertRaisesRegex(ValueError, "another profile or policy"):
                    managed.enroll(self.fixture.root, other, self.fixture.policy)
                self.assertFalse((other / ".parentlock").exists())
                (self.fixture.profile / "lock").symlink_to(f"127.0.0.1:+{process.pid}")
                with self.assertRaisesRegex(ValueError, "profile is still open"):
                    self.fixture.activate()
            finally:
                process.communicate(input=b"x", timeout=5)
        self.assertEqual((self.fixture.current / installer.XPI_NAME).read_bytes(), self.fixture.before)
        self.assertFalse((self.fixture.current.parent / managed.RECORD).exists())

    def test_selects_with_the_stale_posix_companion_link(self):
        link = self.fixture.profile / "lock"
        link.symlink_to("127.0.0.1:+123")
        self.fixture.activate()
        self.assertEqual((self.fixture.current / installer.XPI_NAME).read_bytes(), self.fixture.after)
        self.assertEqual(link.readlink(), Path("127.0.0.1:+123"))

    def test_preserves_legacy_and_unknown_profile_locks(self):
        lock = self.fixture.profile / "lock"
        for target in ("127.0.0.1:123", "unknown:+123"):
            with self.subTest(target=target):
                lock.symlink_to(target)
                with self.assertRaisesRegex(ValueError, "profile has an existing lock"):
                    self.fixture.activate()
                self.assertEqual(lock.readlink(), Path(target))
                lock.unlink()
        lock.write_text("unknown lock file")
        with self.assertRaisesRegex(ValueError, "profile has an existing lock"):
            self.fixture.activate()
        self.assertEqual((self.fixture.current / installer.XPI_NAME).read_bytes(), self.fixture.before)

    def test_select_requires_the_explicit_signed_protocol(self):
        del self.fixture.release["managed_protocol"]
        with self.assertRaisesRegex(ValueError, "does not authorize managed selection"):
            self.fixture.activate()
        self.assertEqual((self.fixture.current / installer.XPI_NAME).read_bytes(), self.fixture.before)

    def test_status_accepts_only_the_health_result_of_the_active_release(self):
        root = self.fixture.root
        self.assertEqual(managed.observed_status(root), {"state": "enrolled", "paused": False})
        self.fixture.activate()
        self.assertEqual(managed.observed_status(root)["state"], "selected")
        (root / "paused").touch()
        report = root / "current" / managed.HEALTH
        receipt = {"release_sha256": self.fixture.release["sha256"], "xpi_sha256": self.fixture.xpi_sha256,
                   "addon_version": self.fixture.addon_version, "result": "passed", "checked_at_unix": 10}
        installer.write_record(report, json.dumps(receipt).encode(), replace=False)
        self.assertEqual(managed.observed_status(root), {"state": "health_check_passed", "paused": True,
                         "release_sha256": receipt["release_sha256"], "addon_version": self.fixture.addon_version,
                         "checked_at_unix": receipt["checked_at_unix"], "xpi_sha256": self.fixture.xpi_sha256})
        receipt["result"] = "failed"
        installer.write_record(report, json.dumps(receipt).encode(), replace=True)
        self.assertEqual(managed.observed_status(root)["state"], "health_check_failed")
        receipt["xpi_sha256"] = "a" * 64
        installer.write_record(report, json.dumps(receipt).encode(), replace=True)
        with self.assertRaisesRegex(ValueError, "invalid health receipt"):
            managed.observed_status(root)

    def test_same_version_enrollment_requires_the_exact_installed_package(self):
        xpi = self.fixture.current / installer.XPI_NAME
        xpi.unlink()
        shutil.copyfile(self.fixture.prepared / installer.XPI_NAME, xpi)
        xpi.chmod(0o400)
        self.fixture.activate()
        self.fixture.activate()
        active = json.loads((self.fixture.current.parent / managed.RECORD).read_bytes())
        self.assertEqual(active, {**self.fixture.release, "addon_version": self.fixture.addon_version,
                                  "xpi_sha256": self.fixture.xpi_sha256, "baseline": True})
        self.assertFalse((self.fixture.root / ("previous-for-" + self.fixture.release["sha256"])).exists())

    def test_retry_backfills_a_legacy_active_record_after_verifying_its_package(self):
        self.fixture.activate()
        active = self.fixture.current.parent / managed.RECORD
        release = json.loads(active.read_bytes())
        saved = release.pop("xpi_sha256")
        installer.write_record(active, json.dumps(release).encode(), replace=True)
        self.assertEqual(managed.observed_status(self.fixture.root)["state"], "selected")
        self.fixture.activate()
        self.assertEqual(json.loads(active.read_bytes()), {**release, "xpi_sha256": saved})
