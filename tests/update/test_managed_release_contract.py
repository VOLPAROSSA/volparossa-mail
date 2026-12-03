# SPDX-License-Identifier: GPL-3.0-only

from contextlib import ExitStack
import json
from pathlib import Path
import sys
import unittest

from tuf.api.metadata import TargetFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from mail_update import ReleaseError, TARGET, signed_release, stage_update
from mail_feed_fixture import MailFeedFixture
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
