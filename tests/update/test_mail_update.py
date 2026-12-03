# SPDX-License-Identifier: GPL-3.0-only

import hashlib
import io
import json
from pathlib import Path
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from securesystemslib.signer import CryptoSigner
from tuf.api import exceptions
from tuf.api.metadata import Metadata

from mail_feed_fixture import MailFeedFixture, SCRIPTS
from mail_update import (
    MAX_FEED_BYTES, MAX_FEED_FILES, PEER_FEED_NAME, PEER_FEED_TYPE,
    PeerFeed, ReleaseError, stage_update,
)
from peer_draft_install import BUNDLE_FILES, HOST_MEMBER, XPI_NAME, bundle

CORE = "a" * 40
SOURCE = "b" * 40


class MailUpdate(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.root / "state"
        self.authority = MailFeedFixture(self.root, SOURCE, CORE)

    def stage(self):
        return stage_update(self.authority.bootstrap, self.authority.feed, self.state, CORE, 1)

    def zip_feed(self, extra=None):
        memory = io.BytesIO()
        with zipfile.ZipFile(memory, "w") as archive:
            for entry in sorted(self.authority.feed.glob("*/*")):
                archive.write(entry, entry.relative_to(self.authority.feed).as_posix())
            if extra is not None:
                archive.writestr(extra, b"unexpected")
        return memory.getvalue()

    def stage_peer(self, payload, *, sha=None, ephemeral=False, receipt_overrides=None):
        peer = PeerFeed(self.root / "volparossa", self.root / "agent.sock",
                        None if ephemeral else self.root / "peer-cache", "c" * 64, 4)
        expected_cache = ["--ephemeral-cache"] if ephemeral else ["--cache", peer.cache]

        def core_receipt(command, **options):
            output = command[-1]
            self.assertEqual(command, [
                peer.core, "--control-socket", peer.control, "content", "fetch-name",
                "--publisher-key", peer.publisher, "--name", PEER_FEED_NAME,
                "--min-revision", "4", *expected_cache,
                "--expected-content-type", PEER_FEED_TYPE, "--max-object-bytes", str(MAX_FEED_BYTES),
                "--quota-bytes", str(MAX_FEED_BYTES), "--local-output", output,
            ])
            self.assertTrue(options["check"])
            output.write_bytes(payload)
            output.chmod(0o600)
            report = dict(operation="named_content_download", publisher_key=peer.publisher, name=PEER_FEED_NAME,
                          local_delivery=True, local_output=str(output), origin_authenticated=False,
                          origin_body_bytes=0, revision=4, bytes=len(payload),
                          sha256=sha or hashlib.sha256(payload).hexdigest())
            if ephemeral:
                report.update(cache_only=False, origin_range_requests=0, peer_bytes=len(payload),
                              provider_peer_ids=["fixture-custody-peer"])
            report.update(receipt_overrides or {})
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(report).encode())

        with patch("mail_update.subprocess.run", side_effect=core_receipt) as invoked:
            result = stage_update(self.authority.bootstrap, peer, self.state, CORE, 1)
            invoked.assert_called_once()
            return result

    def test_core_received_archive_stages_only_the_tuf_authorized_package(self):
        package = b"package signed by the Mail release authority"
        self.authority.publish(1, 1, package)
        staged = self.stage_peer(self.zip_feed())
        self.assertEqual((self.state / (staged["sha256"] + ".tar.gz")).read_bytes(), package)
        self.assertEqual(list(self.state.glob("**/feed.zip")), [])

    def test_ephemeral_core_download_requires_an_entirely_peer_received_signed_archive(self):
        package = b"package signed for retrieval through the system Core agent"
        self.authority.publish(1, 1, package)
        archive = self.zip_feed()
        invalid_receipts = ({"origin_range_requests": 1}, {"origin_range_requests": False}, {"origin_body_bytes": 0.0},
                            {"cache_only": True}, {"peer_bytes": len(archive) - 1}, {"bytes": float(len(archive))},
                            {"provider_peer_ids": "not-a-list"}, {"provider_peer_ids": [""]}, {"provider_peer_ids": []})
        for overrides in invalid_receipts:
            with self.subTest(receipt=overrides), self.assertRaisesRegex(ReleaseError, "entirely from peers"):
                self.stage_peer(archive, ephemeral=True, receipt_overrides=overrides)
            self.assertFalse((self.state / "staged.json").exists())
        staged = self.stage_peer(archive, ephemeral=True)
        self.assertEqual((self.state / (staged["sha256"] + ".tar.gz")).read_bytes(), package)
        self.assertEqual(list(self.state.glob("**/feed.zip")), [])

    def test_ephemeral_core_download_cannot_reuse_a_cache(self):
        with self.assertRaises(ReleaseError):
            PeerFeed(self.root / "volparossa", self.root / "agent.sock", None, "c" * 64, 4, reuse_cache=True)

    def test_core_receipt_does_not_authorize_another_tuf_signer(self):
        self.authority.publish(1, 1, b"wrong Mail signer", target_signer=CryptoSigner.generate_ed25519())
        with self.assertRaises(exceptions.UnsignedMetadataError):
            self.stage_peer(self.zip_feed())
        self.assertFalse((self.state / "staged.json").exists())

    def test_peer_archive_must_match_the_core_receipt(self):
        self.authority.publish(1, 1, b"exact readback")
        with self.assertRaisesRegex(ReleaseError, "differs from Core's verified receipt"):
            self.stage_peer(self.zip_feed(), sha="0" * 64)
        self.assertFalse((self.state / "staged.json").exists())

    def test_peer_archive_rejects_non_feed_files_without_extraction(self):
        self.authority.publish(1, 1, b"valid package, invalid archive")
        for path in ("../outside", "targets/unexpected/child"):
            with self.subTest(path=path):
                with self.assertRaisesRegex(ReleaseError, "invalid Mail update feed archive member"):
                    self.stage_peer(self.zip_feed(extra=path))
                self.assertFalse((self.state / "staged.json").exists())
        self.assertFalse((self.root / "outside").exists())

    def test_feed_directory_is_bounded_before_zipfile_parses_members(self):
        self.authority.publish(1, 1, b"authorized package")
        existing = self.zip_feed()
        malformed_size = bytearray(existing)
        struct.pack_into("<I", malformed_size, len(malformed_size) - 10, 0x7FFFFFFF)
        zip64 = bytearray(existing)
        zip64[-42:-38] = b"PK\x06\x07"
        memory = io.BytesIO()
        with zipfile.ZipFile(memory, "w") as archive:
            for index in range(MAX_FEED_FILES + 1):
                archive.writestr(f"metadata/{index}.json", b"")
        for payload in (bytes(malformed_size), bytes(zip64), memory.getvalue()):
            with patch("mail_update.zipfile.ZipFile") as parse:
                with self.assertRaisesRegex(ReleaseError, "feed ZIP directory"):
                    self.stage_peer(payload)
                parse.assert_not_called()
        self.assertFalse((self.state / "staged.json").exists())

    def test_receipt_only_follows_exact_verified_bytes(self):
        old = b"previous paired Mail test artifact"
        next_release = b"next paired Mail test artifact"
        self.authority.publish(1, 1, old)
        result = subprocess.run(
            [sys.executable, "-I", "-B", SCRIPTS / "mail_update.py",
             "--trusted-root", self.authority.bootstrap, "--feed", self.authority.feed, "--state", self.state,
             "--core-revision", CORE, "--min-sequence", "1"],
            check=True, capture_output=True, timeout=15,
        )
        first = json.loads(result.stdout)
        self.assertEqual(first.pop("state"), "verified")
        self.assertEqual(self.stage(), first)
        self.assertEqual((self.state / (first["sha256"] + ".tar.gz")).read_bytes(), old)
        target = self.authority.publish(2, 2, next_release)
        target.write_bytes(b"x" * len(next_release))
        with self.assertRaises(exceptions.LengthOrHashMismatchError):
            self.stage()
        self.assertEqual(json.loads((self.state / "staged.json").read_bytes()), first)
        self.assertFalse((self.state / (hashlib.sha256(next_release).hexdigest() + ".tar.gz")).exists())
        target.write_bytes(next_release)
        second = self.stage()
        self.assertEqual(second["sequence"], 2)
        self.assertEqual((self.state / (second["sha256"] + ".tar.gz")).read_bytes(), next_release)
        self.assertEqual((self.state / (first["sha256"] + ".tar.gz")).read_bytes(), old)

    def test_prepare_publishes_the_verified_bundle_and_rechecks_it_on_retry(self):
        source = self.root / "candidate.tar.gz"
        bundle(source)
        self.authority.publish(1, 1, source.read_bytes())
        result = subprocess.run(
            [sys.executable, "-I", "-B", SCRIPTS / "mail_update.py",
             "--trusted-root", self.authority.bootstrap, "--feed", self.authority.feed, "--state", self.state,
             "--core-revision", CORE, "--min-sequence", "1", "--prepare-package"],
            check=True, capture_output=True, timeout=15,
        )
        prepared = json.loads(result.stdout)
        self.assertEqual(prepared.pop("state"), "prepared")
        installed = Path(prepared.pop("package"))
        self.assertEqual(installed, self.state / "packages" / prepared["sha256"])
        self.assertEqual(json.loads((self.state / "staged.json").read_bytes()), prepared)
        with tarfile.open(source) as archive:
            for name in (*BUNDLE_FILES, XPI_NAME):
                path = installed / name
                self.assertEqual(path.read_bytes(), archive.extractfile(name).read())
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o500 if name == HOST_MEMBER else 0o400)
                self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertEqual(stage_update(self.authority.bootstrap, self.authority.feed, self.state, CORE, 1, prepare_package=True), prepared)
        (installed / "extra").touch()
        with self.assertRaisesRegex(ValueError, "unexpected files"):
            stage_update(self.authority.bootstrap, self.authority.feed, self.state, CORE, 1, prepare_package=True)
        self.assertEqual(json.loads((self.state / "staged.json").read_bytes()), prepared)

    def test_signed_bundle_cannot_extract_an_unexpected_path_or_add_privileges(self):
        source = self.root / "candidate.tar.gz"
        bundle(source)
        self.authority.publish(1, 1, source.read_bytes())
        verified = stage_update(self.authority.bootstrap, self.authority.feed, self.state, CORE, 1, prepare_package=True)
        for version, violation, expected in (
            (2, "path", "invalid paired Mail update package member"),
            (3, "permissions", "changes its identity or permission contract"),
        ):
            with self.subTest(violation=violation):
                artifact = io.BytesIO()
                with tarfile.open(source) as original, tarfile.open(fileobj=artifact, mode="w:gz") as modified:
                    for member in original:
                        data = original.extractfile(member).read()
                        if violation == "permissions" and member.name == XPI_NAME:
                            data = self.xpi_with_extra_permission(data)
                        member.size = len(data)
                        modified.addfile(member, io.BytesIO(data))
                    if violation == "path":
                        extra = tarfile.TarInfo("../outside")
                        extra.size = 1
                        modified.addfile(extra, io.BytesIO(b"x"))
                self.authority.publish(version, version, artifact.getvalue())
                with self.assertRaisesRegex(ValueError, expected):
                    stage_update(self.authority.bootstrap, self.authority.feed, self.state, CORE, 1, prepare_package=True)
                self.assertEqual(json.loads((self.state / "staged.json").read_bytes()), verified)
                self.assertEqual([path.name for path in (self.state / "packages").iterdir()], [verified["sha256"]])
                digest = hashlib.sha256(artifact.getvalue()).hexdigest()
                self.assertFalse((self.state / f"{digest}.tar.gz").exists())
                self.assertFalse((self.state / "outside").exists())

    def xpi_with_extra_permission(self, data):
        result = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(data)) as original, zipfile.ZipFile(result, "w") as modified:
            for member in original.infolist():
                contents = original.read(member)
                if member.filename == "manifest.json":
                    manifest = json.loads(contents)
                    manifest["permissions"].append("messagesModify")
                    contents = json.dumps(manifest).encode()
                modified.writestr(member, contents)
        return result.getvalue()

    def test_fresh_metadata_cannot_roll_back_or_reuse_release_sequence(self):
        self.authority.publish(1, 3, b"current")
        current = self.stage()
        for version, sequence in ((2, 2), (3, 3)):
            with self.subTest(sequence=sequence):
                self.authority.publish(version, sequence, b"different")
                with self.assertRaisesRegex(ReleaseError, "older or reused"):
                    self.stage()
                self.assertEqual(json.loads((self.state / "staged.json").read_bytes()), current)

    def test_targets_signature_must_match_enrolled_authority(self):
        self.authority.publish(1, 1, b"wrong signer", target_signer=CryptoSigner.generate_ed25519())
        with self.assertRaises(exceptions.UnsignedMetadataError):
            self.stage()
        self.assertFalse((self.state / "staged.json").exists())

    def test_expired_timestamp_cannot_stage(self):
        self.authority.publish(1, 1, b"outdated", expired=True)
        with self.assertRaises(exceptions.ExpiredMetadataError):
            self.stage()
        self.assertFalse((self.state / "staged.json").exists())

    def test_update_must_match_locally_enrolled_core_revision(self):
        self.authority.publish(1, 1, b"wrong Core", core="c" * 40)
        with self.assertRaisesRegex(ReleaseError, "incompatible"):
            self.stage()
        self.assertFalse((self.state / "staged.json").exists())

    def test_existing_installation_can_reject_an_older_first_offer(self):
        self.authority.publish(1, 1, b"old but signed")
        with self.assertRaisesRegex(ReleaseError, "older than the local minimum"):
            stage_update(self.authority.bootstrap, self.authority.feed, self.state, CORE, 2)
        self.assertFalse((self.state / "staged.json").exists())

    def test_feed_cannot_point_to_local_files(self):
        target = self.authority.publish(1, 1, b"same bytes elsewhere")
        outside = self.root / "outside.tar.gz"
        target.rename(outside)
        target.symlink_to(outside)
        with self.assertRaises(exceptions.DownloadError):
            self.stage()
        self.assertFalse((self.state / "staged.json").exists())

    def test_new_bootstrap_cannot_replace_the_enrolled_root(self):
        self.authority.publish(1, 1, b"authorized")
        self.stage()
        self.authority.bootstrap.write_bytes(b"{}")
        with self.assertRaisesRegex(ReleaseError, "root changed"):
            self.stage()

    def test_cached_rotation_rejects_replayed_target_authority_on_next_run(self):
        self.authority.publish(1, 1, b"old signer")
        self.stage()
        root = Metadata.from_bytes(self.authority.bootstrap.read_bytes()).signed
        root.version = 2
        old_signer = self.authority.signers["targets"]
        root.revoke_key(old_signer.public_key.keyid, "targets")
        self.authority.signers["targets"] = CryptoSigner.generate_ed25519()
        root.add_key(self.authority.signers["targets"].public_key, "targets")
        rotation = self.authority.metadata / "2.root.json"
        rotation.write_bytes(self.authority.signed(root, "root"))
        self.authority.publish(2, 2, b"new signer")
        confirmed = self.stage()

        rotation.unlink()
        self.authority.publish(3, 3, b"old signer again", target_signer=old_signer)
        with self.assertRaises(exceptions.UnsignedMetadataError):
            self.stage()
        self.assertEqual(json.loads((self.state / "staged.json").read_bytes()), confirmed)

    def test_invalid_initial_root_can_be_corrected_in_the_same_state(self):
        self.authority.publish(1, 1, b"authorized")
        valid = self.authority.bootstrap.read_bytes()
        self.authority.bootstrap.write_bytes(b"{}")
        with self.assertRaises(exceptions.RepositoryError):
            self.stage()
        self.authority.bootstrap.write_bytes(valid)
        self.assertEqual(self.stage()["sequence"], 1)


if __name__ == "__main__":
    unittest.main()
