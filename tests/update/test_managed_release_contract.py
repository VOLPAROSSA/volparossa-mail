# SPDX-License-Identifier: GPL-3.0-only

from pathlib import Path
import sys
import unittest

from tuf.api.metadata import TargetFile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from mail_update import ReleaseError, TARGET, signed_release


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
