# SPDX-License-Identifier: GPL-3.0-only

from io import BytesIO
import json
from pathlib import Path
import tarfile
import tempfile
import unittest

from public_ai_peer_trial import PeerObserver, ProofMismatch, check_peer_join
from verify_public_ai_bundle import ARCHIVE, HOST, XPI, digest, verify


def peer_records() -> tuple[dict, dict, dict]:
    result = {"source_manifest_id": "a" * 64, "total_parts": 2, "package_count": 1,
              "synthesis_levels": 1, "provider_keys": ["b" * 64, "c" * 64], "execution_complete": True}
    native = {"broker": "core-public-service", "passed": True, "native_answer": True, "native_cancel": True,
              "profile_removed": True, "cleanup_confirmed": True, "first_task_id": "d" * 32,
              "cancel_task_id": "e" * 32, "context_sha256": "f" * 64, "answer_sha256": "1" * 64,
              "first_result": dict(result, joining="hierarchical_peer_synthesis"),
              "real_peer_execution": False, "no_unapproved_connection": False}
    core = dict(result, source_sha256="f" * 64, output_sha256="1" * 64, answer_complete=True,
                exact_native_receipts_verified=True)
    workers = {"no_dispatch_before_consent": True, "observed_workers_ended": True,
               "cancel_target_had_live_peer_worker": True, "real_fragment_peers": ["relay3", "relay4"],
               "observed_synthesis_levels": [1]}
    return native, core, workers


class PublicPeerTrial(unittest.TestCase):
    def test_only_the_current_observer_authorizes_a_stage(self) -> None:
        with tempfile.TemporaryDirectory() as work:
            directory = Path(work)
            observer = PeerObserver(directory)
            self.assertFalse(observer.authorized("authorize.json", "allow_explicit_public_submit"))
            observer.mark("pre-consent.json", "prefill_without_dispatch")
            with self.assertRaises(FileExistsError):
                observer.mark("pre-consent.json", "prefill_without_dispatch")
            with self.assertRaises(ProofMismatch):
                PeerObserver(directory)
            (directory / "authorize.json").write_text(json.dumps({"version": 1, "event": "allow_scoped_public_cancel"}))
            with self.assertRaises(ProofMismatch):
                observer.authorized("authorize.json", "allow_explicit_public_submit")
            (directory / "authorize.json").write_text(json.dumps({"version": 1, "event": "allow_explicit_public_submit"}))
            self.assertTrue(observer.authorized("authorize.json", "allow_explicit_public_submit"))

    def test_join_refuses_a_mismatched_response_or_unobserved_worker(self) -> None:
        native, core, workers = peer_records()
        check_peer_join(native, core, workers)
        cases = (
            (dict(native, broker="synthetic-public-wire-fixture"), core, workers),
            (dict(native, cancel_task_id=native["first_task_id"]), core, workers),
            (native, dict(core, output_sha256="2" * 64), workers),
            (native, dict(core, provider_keys=["b" * 64, "2" * 64]), workers),
            (native, dict(core, source_manifest_id="3" * 64), workers),
            (native, core, dict(workers, observed_synthesis_levels=[])),
            (native, core, dict(workers, observed_workers_ended=False)),
        )
        for records in cases:
            with self.subTest(records=records), self.assertRaises(ProofMismatch):
                check_peer_join(*records)

    def test_bundle_requires_the_tested_archive_and_independently_pinned_host(self) -> None:
        xpi, host = b"fixture add-on", b"fixture native host"
        native, result, workers = peer_records()
        provision = {"files": {HOST: {"bytes": len(host), "sha256": digest(host)}}, "xpi_sha256": digest(xpi)}
        native["xpi_sha256"] = digest(xpi)
        installed = {"passed": True, "installed_from_bundle": True, "no_unapproved_connection": True,
                     "native_answer": True, "native_cancel": True, "profile_removed": True,
                     "real_peer_execution": False, "xpi_sha256": digest(xpi)}
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for name, data in (("panel", native), ("result", result), ("observation", workers), ("provision", provision)):
                (root / f"agent-cooperative-mail-{name}.json").write_text(json.dumps(data))

            def export(host_bytes: bytes) -> str:
                with tarfile.open(root / ARCHIVE, "w:gz") as archive:
                    for name, body, mode in ((XPI, xpi, 0o644), (HOST, host_bytes, 0o755)):
                        member = tarfile.TarInfo(name)
                        member.size, member.mode = len(body), mode
                        archive.addfile(member, BytesIO(body))
                checksum = digest((root / ARCHIVE).read_bytes())
                (root / f"{ARCHIVE}.sha256").write_text(f"{checksum}  {ARCHIVE}\n")
                return checksum

            original = export(host)
            (root / "receipt.json").write_text(json.dumps(dict(installed, archive_sha256=original)))
            self.assertEqual(verify(root, root)["native_host_sha256"], digest(host))
            changed = export(b"replacement native host")
            with self.assertRaisesRegex(ProofMismatch, "checksum and installation receipt disagree"):
                verify(root, root)
            (root / "receipt.json").write_text(json.dumps(dict(installed, archive_sha256=changed)))
            with self.assertRaisesRegex(ProofMismatch, "native host bytes differ"):
                verify(root, root)
