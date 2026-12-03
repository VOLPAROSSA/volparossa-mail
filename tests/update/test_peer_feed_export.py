# SPDX-License-Identifier: GPL-3.0-only

import gzip
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from securesystemslib.signer import CryptoSigner
from tuf.ngclient import Updater

from mail_feed_fixture import MailFeedFixture, SCRIPTS
from mail_update import ArchiveFetcher, TARGET, UPDATE_HOST, bound_feed_directory
import mail_update_feed
from peer_draft_install import bundle


class PeerFeedExport(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.authority = MailFeedFixture(self.work / "authority", "b" * 40, "a" * 40)
        self.authority.bootstrap.chmod(0o600)
        package = self.work / "package.tar.gz"
        bundle(package)
        self.package = package.read_bytes()
        self.archive_sha256 = hashlib.sha256(self.package).hexdigest()
        self.target = self.authority.publish(1, 2, self.package, managed_protocol=1, rollout_percent=30)
        self.destination = self.work / "export"
        self.destination.mkdir(mode=0o700)

    def export(self, filename="feed.zip", trusted_root=None, **pins):
        arguments = {"core-revision": self.authority.core, "mail-revision": self.authority.source,
                     "sequence": "2", "rollout-percent": "30", "archive-sha256": self.archive_sha256, **pins}
        command = [sys.executable, "-I", "-B", str(SCRIPTS / "mail_update_feed.py"),
                   "--trusted-root", str(trusted_root or self.authority.bootstrap), "--feed", str(self.authority.feed),
                   "--output", str(self.destination / filename)]
        for key, value in arguments.items():
            command.extend(("--" + key, str(value)))
        return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)

    def assert_refused(self, result, reason):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(reason, result.stderr.decode(errors="replace"))

    def assert_exported(self, result, filename="feed.zip"):
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        output = self.destination / filename
        encoded = output.read_bytes()
        report = json.loads(result.stdout)
        self.assertEqual(report["feed_sha256"], hashlib.sha256(encoded).hexdigest())
        self.assertEqual(report["feed_bytes"], len(encoded))
        self.assertEqual(report["archive_sha256"], self.archive_sha256)
        self.assertEqual((report["sequence"], report["rollout_percent"]), (2, 30))
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        return encoded

    def test_exact_authenticated_members_are_deterministic_and_readable_by_the_real_consumer(self):
        needed = {"metadata/timestamp.json": self.authority.metadata / "timestamp.json",
                  "metadata/1.snapshot.json": self.authority.metadata / "1.snapshot.json",
                  "metadata/1.targets.json": self.authority.metadata / "1.targets.json",
                  "targets/" + self.target.name: self.target}
        original = {name: path.read_bytes() for name, path in needed.items()}
        first = self.assert_exported(self.export())
        second = self.assert_exported(self.export("same.zip"), "same.zip")
        self.assertEqual(first, second)
        self.assertEqual({name: path.read_bytes() for name, path in needed.items()}, original)
        with zipfile.ZipFile(io.BytesIO(first)) as archive:
            self.assertEqual(len(archive.infolist()), len(needed))
            self.assertEqual(set(archive.namelist()), set(needed))
            for name, expected in original.items():
                self.assertEqual(archive.read(name), expected)
        metadata = self.work / "consumer-metadata"
        metadata.mkdir(mode=0o700)
        with io.BytesIO(first) as stream:
            count = bound_feed_directory(stream, len(first))
            with zipfile.ZipFile(stream) as archive:
                updater = Updater(str(metadata), f"https://{UPDATE_HOST}/metadata/",
                                  target_base_url=f"https://{UPDATE_HOST}/targets/",
                                  fetcher=ArchiveFetcher(archive, count),
                                  bootstrap=self.authority.bootstrap.read_bytes())
                target = updater.get_targetinfo(TARGET)
                self.assertIsNotNone(target)
                downloaded = self.work / "consumer-package.tar.gz"
                updater.download_target(target, str(downloaded))
                self.assertEqual(downloaded.read_bytes(), self.package)

    def test_unrelated_key_files_and_stale_metadata_are_excluded(self):
        secret = b"synthetic private signing material that must stay local"
        extras = [self.authority.metadata / "signing.key", self.authority.targets / "private.pem",
                  self.authority.feed / "root-private.json", self.authority.metadata / "99.targets.json"]
        for path in extras:
            path.write_bytes(secret)
        encoded = self.assert_exported(self.export())
        with zipfile.ZipFile(io.BytesIO(encoded)) as archive:
            self.assertEqual(set(archive.namelist()), {"metadata/timestamp.json", "metadata/1.snapshot.json",
                                                     "metadata/1.targets.json", "targets/" + self.target.name})
        self.assertNotIn(secret, encoded)
        for path in extras:
            self.assertEqual(path.read_bytes(), secret)

    def test_existing_regular_or_symlink_output_keeps_its_original_bytes(self):
        preserved = self.destination / "feed.zip"
        original = b"retain this existing owner output"
        preserved.write_bytes(original)
        refused = self.export()
        self.assert_refused(refused, "fresh output")
        self.assertEqual(preserved.read_bytes(), original)
        preserved.unlink()
        owner_file = self.work / "owner-file"
        owner_file.write_bytes(original)
        preserved.symlink_to(owner_file)
        refused = self.export()
        self.assert_refused(refused, "fresh output")
        self.assertTrue(preserved.is_symlink())
        self.assertEqual(owner_file.read_bytes(), original)
        self.assertEqual(set(self.destination.iterdir()), {preserved})

    def test_wrong_targets_signer_and_modified_package_publish_no_archive(self):
        self.authority.publish(2, 2, self.package, managed_protocol=1, rollout_percent=30,
                               target_signer=CryptoSigner.generate_ed25519())
        refused = self.export()
        self.assert_refused(refused, "targets was signed by 0/1 keys")
        self.assertFalse((self.destination / "feed.zip").exists())
        target = self.authority.publish(3, 2, self.package, managed_protocol=1, rollout_percent=30)
        target.write_bytes(self.package[:-1] + bytes([self.package[-1] ^ 1]))
        refused = self.export()
        self.assert_refused(refused, "does not match expected hash")
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_requested_source_policy_and_digest_must_match_the_signed_offer(self):
        cases = (({"core-revision": "c" * 40}, "invalid or incompatible paired Mail release"),
                 ({"sequence": "3"}, "paired Mail release is older than the local minimum"),
                 ({"mail-revision": "c" * 40}, "signed Mail offer differs"),
                 ({"rollout-percent": "31"}, "signed Mail offer differs"),
                 ({"archive-sha256": "0" * 64}, "signed Mail offer differs"),
                 ({"recovery-for": "d" * 64}, "signed Mail offer differs"))
        for pins, reason in cases:
            with self.subTest(pins=pins):
                refused = self.export(**pins)
                self.assert_refused(refused, reason)
                self.assertEqual(list(self.destination.iterdir()), [])

    def test_recovery_binding_is_exported_only_when_explicitly_matched(self):
        self.target = self.authority.publish(2, 2, self.package, managed_protocol=1,
                                             rollout_percent=30, recovery_for="d" * 64)
        for pins in ({}, {"recovery-for": "e" * 64}):
            with self.subTest(pins=pins):
                refused = self.export(**pins)
                self.assert_refused(refused, "signed Mail offer differs")
                self.assertEqual(list(self.destination.iterdir()), [])
        self.assert_exported(self.export(**{"recovery-for": "d" * 64}))

    def test_trusted_root_inside_the_feed_cannot_establish_independent_trust(self):
        untrusted_root = self.authority.feed / "root.json"
        untrusted_root.write_bytes(self.authority.bootstrap.read_bytes())
        untrusted_root.chmod(0o600)
        self.assert_refused(self.export(trusted_root=untrusted_root), "trusted root must be outside")
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_authentic_signed_offer_still_requires_a_complete_native_bundle(self):
        contents = io.BytesIO()
        with tarfile.open(fileobj=contents, mode="w"):
            pass
        incomplete = gzip.compress(contents.getvalue(), mtime=0)
        self.archive_sha256 = hashlib.sha256(incomplete).hexdigest()
        self.authority.publish(2, 2, incomplete, managed_protocol=1, rollout_percent=30)
        self.assert_refused(self.export(), "paired Mail update package is incomplete")
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_swapped_output_ancestor_cannot_redirect_publication_into_the_feed(self):
        ancestor = self.work / "publication"
        ancestor.mkdir(mode=0o700)
        output_parent = ancestor / "export"
        output_parent.mkdir(mode=0o700)
        replacement = self.authority.feed / "export"
        replacement.mkdir(mode=0o700)
        original_feed = {path.relative_to(self.authority.feed): path.read_bytes()
                         for path in self.authority.feed.rglob("*") if path.is_file()}
        held_ancestor = self.work / "held-publication"
        original_temporary_directory = tempfile.TemporaryDirectory
        swapped = False

        def swap_before_workspace(*args, **kwargs):
            nonlocal swapped
            if not swapped:
                ancestor.rename(held_ancestor)
                ancestor.symlink_to(self.authority.feed, target_is_directory=True)
                swapped = True
            return original_temporary_directory(*args, **kwargs)

        expected = mail_update_feed.ExpectedRelease(
            self.authority.core, self.authority.source, 2, 30, self.archive_sha256, None,
        )
        with patch.object(mail_update_feed.tempfile, "TemporaryDirectory", swap_before_workspace):
            with self.assertRaisesRegex(mail_update_feed.ReleaseError, "output directory moved during export"):
                mail_update_feed.prepare_feed(
                    self.authority.bootstrap, self.authority.feed, output_parent / "feed.zip", expected,
                )
        self.assertTrue(swapped)
        self.assertEqual(list(replacement.iterdir()), [])
        self.assertEqual(list((held_ancestor / "export").iterdir()), [])
        self.assertEqual({path.relative_to(self.authority.feed): path.read_bytes()
                          for path in self.authority.feed.rglob("*") if path.is_file()}, original_feed)
