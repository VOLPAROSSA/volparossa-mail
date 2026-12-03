# SPDX-License-Identifier: GPL-3.0-only

from contextlib import ExitStack
import json
from pathlib import Path
import sys
import unittest

from securesystemslib.signer import CryptoSigner
from tuf.api import exceptions
from tuf.api.metadata import TargetFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from mail_update import ReleaseError, TARGET, signed_release, stage_update
from mail_feed_fixture import MailFeedFixture
from mail_managed_install import ManagedSelectionDeferred
from peer_draft_install import XPI_NAME

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_mail_managed_install import ManagedFixture


class ManagedReleaseContract(unittest.TestCase):
    def test_only_the_supported_explicit_protocol_is_preserved_in_release_authority(self):
        source, core = "b" * 40, "a" * 40
        target = TargetFile.from_data(TARGET, b"synthetic release bytes", ["sha256"])
        target.unrecognized_fields["custom"] = dict(sequence=2, source_revision=source, core_revision=core)
        self.assertNotIn("managed_protocol", signed_release(target, core))
        target.unrecognized_fields["custom"]["managed_protocol"] = 1
        self.assertEqual(signed_release(target, core)["managed_protocol"], 1)
        for protocol in (True, "1", 2):
            with self.subTest(protocol=protocol):
                target.unrecognized_fields["custom"]["managed_protocol"] = protocol
                with self.assertRaisesRegex(ReleaseError, "unsupported managed Mail release protocol"):
                    signed_release(target, core)

    def test_signed_staging_selects_only_the_explicitly_authorized_managed_package(self):
        site = ManagedFixture(self.enterContext(ExitStack()))
        work = site.root.parent
        feed = MailFeedFixture(work, site.release["source_revision"], site.release["core_revision"])
        state = work / "update"
        bundle = site.archive.read_bytes()
        feed.publish(1, 1, bundle)
        with self.assertRaisesRegex(ReleaseError, "does not authorize managed selection"):
            stage_update(feed.bootstrap, feed.feed, state, feed.core, 1, managed=site.root)
        self.assertFalse((state / "staged.json").exists())
        self.assertEqual((site.current / XPI_NAME).read_bytes(), site.before)
        feed.publish(2, 2, bundle, managed_protocol=1)
        record = stage_update(feed.bootstrap, feed.feed, state, feed.core, 1, managed=site.root)
        self.assertEqual(record, site.release)
        self.assertEqual(json.loads((state / "staged.json").read_bytes()), record)
        self.assertEqual((site.current / XPI_NAME).read_bytes(), site.after)
        self.assertEqual(site.registration.read_bytes(), site.original_registration)

    def test_signed_recovery_requires_an_exact_digest_and_managed_authority(self):
        source, core = "b" * 40, "a" * 40
        target = TargetFile.from_data(TARGET, b"synthetic recovery bytes", ["sha256"])
        custom = dict(sequence=3, source_revision=source, core_revision=core, recovery_for="c" * 64)
        target.unrecognized_fields["custom"] = custom
        with self.assertRaisesRegex(ReleaseError, "invalid managed Mail recovery authority"):
            signed_release(target, core)
        custom["managed_protocol"] = 1
        self.assertEqual(signed_release(target, core)["recovery_for"], "c" * 64)
        for invalid in (None, True, "C" * 64, "c" * 63, target.hashes["sha256"]):
            with self.subTest(invalid=invalid):
                custom["recovery_for"] = invalid
                with self.assertRaisesRegex(ReleaseError, "invalid managed Mail recovery authority"):
                    signed_release(target, core)

    def test_only_the_enrolled_authority_can_recover_the_current_failure(self):
        site = ManagedFixture(self.enterContext(ExitStack()))
        feed = MailFeedFixture(site.root.parent, site.release["source_revision"], site.release["core_revision"])
        state = site.root.parent / "update"

        def select():
            return stage_update(feed.bootstrap, feed.feed, state, feed.core, 1, managed=site.root)

        feed.publish(1, 2, site.archive.read_bytes(), managed_protocol=1)
        previous = select()
        evidence = site.record_health("failed")
        archive = site.candidate("0.1.8").read_bytes()
        signed_for = previous["sha256"]
        feed.publish(2, 3, archive, managed_protocol=1, recovery_for=signed_for,
                     target_signer=CryptoSigner.generate_ed25519())
        with self.assertRaises(exceptions.RepositoryError):
            select()
        self.assertEqual(json.loads((state / "staged.json").read_bytes()), previous)
        feed.publish(3, 3, archive, managed_protocol=1, recovery_for="a" * 64)
        with self.assertRaisesRegex(ValueError, "does not match the selected Mail release"):
            select()
        self.assertEqual((site.current / XPI_NAME).read_bytes(), site.after)
        feed.publish(4, 4, archive, managed_protocol=1, recovery_for=signed_for)
        recovered = select()
        self.assertEqual(recovered["recovery_for"], signed_for)
        self.assertEqual((site.root / ("previous-for-" + recovered["sha256"]) / "health.json").read_bytes(), evidence)
        feed.publish(5, 3, archive, managed_protocol=1, recovery_for=signed_for)
        with self.assertRaisesRegex(ReleaseError, "older or reused a sequence"):
            select()
        self.assertEqual(json.loads((state / "staged.json").read_bytes()), recovered)

    def test_rollout_scope_and_bounds_are_signed(self):
        source, core = "b" * 40, "a" * 40
        target = TargetFile.from_data(TARGET, b"synthetic rollout bytes", ["sha256"])
        custom = dict(sequence=3, source_revision=source, core_revision=core, rollout_percent=30)
        target.unrecognized_fields["custom"] = custom
        with self.assertRaisesRegex(ReleaseError, "invalid managed Mail rollout policy"):
            signed_release(target, core)
        custom["managed_protocol"] = 1
        self.assertEqual(signed_release(target, core)["rollout_percent"], 30)
        for invalid in (None, True, "30", -1, 101):
            with self.subTest(invalid=invalid):
                custom["rollout_percent"] = invalid
                with self.assertRaisesRegex(ReleaseError, "invalid managed Mail rollout policy"):
                    signed_release(target, core)

    def test_fresh_signed_rollout_policy_can_change_without_replacing_the_release(self):
        site = ManagedFixture(self.enterContext(ExitStack()))
        feed = MailFeedFixture(site.root.parent, site.release["source_revision"], site.release["core_revision"])
        state = site.root.parent / "update"
        archive = site.archive.read_bytes()
        feed.bootstrap.chmod(0o644)

        def select():
            return stage_update(feed.bootstrap, feed.feed, state, feed.core, 1, managed=site.root, scheduled=True)

        feed.publish(1, 2, archive, managed_protocol=1, rollout_percent=0)
        with self.assertRaises(ManagedSelectionDeferred) as deferred:
            select()
        self.assertEqual(deferred.exception.reason, "outside_rollout")
        self.assertEqual((site.current / XPI_NAME).read_bytes(), site.before)
        feed.publish(2, 2, archive, managed_protocol=1, rollout_percent=100)
        self.assertEqual(select()["rollout_percent"], 100)
        self.assertEqual((site.current / XPI_NAME).read_bytes(), site.after)
        feed.publish(3, 2, archive, managed_protocol=1, rollout_percent=0)
        self.assertEqual(select()["rollout_percent"], 0)
        self.assertEqual((site.current / XPI_NAME).read_bytes(), site.after)
        feed.publish(4, 2, site.candidate("0.1.8").read_bytes(), managed_protocol=1, rollout_percent=100)
        with self.assertRaisesRegex(ReleaseError, "older or reused a sequence"):
            select()
        feed.publish(5, 2, archive, managed_protocol=1)
        with self.assertRaisesRegex(ReleaseError, "older or reused a sequence"):
            select()

    def test_scheduled_bootstrap_protects_the_bytes_it_actually_reads(self):
        site = ManagedFixture(self.enterContext(ExitStack()))
        feed = MailFeedFixture(site.root.parent, site.release["source_revision"], site.release["core_revision"])
        state = site.root.parent / "update"
        feed.publish(1, 2, site.archive.read_bytes(), managed_protocol=1, rollout_percent=100)
        root = feed.bootstrap

        def select():
            return stage_update(root, feed.feed, state, feed.core, 1, managed=site.root, scheduled=True)

        root.chmod(0o660)
        with self.assertRaisesRegex(ReleaseError, "owner-controlled trusted root"):
            select()
        original = root.with_suffix(".original")
        root.chmod(0o644)
        root.rename(original)
        root.symlink_to(original)
        with self.assertRaises(OSError):
            select()
        self.assertFalse(state.exists())
        root.unlink()
        original.rename(root)
        self.assertEqual(select()["sha256"], site.release["sha256"])
