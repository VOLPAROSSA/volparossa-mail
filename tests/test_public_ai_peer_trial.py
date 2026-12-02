# SPDX-License-Identifier: GPL-3.0-only

import json
from pathlib import Path
import tempfile
import unittest

from public_ai_peer_trial import PeerObserver, ProofMismatch, check_peer_join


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
        result = {"source_manifest_id": "a" * 64, "total_parts": 2, "package_count": 1,
                  "synthesis_levels": 1, "provider_keys": ["b" * 64, "c" * 64], "execution_complete": True}
        native = {"broker": "core-public-service", "passed": True, "native_answer": True, "native_cancel": True,
                  "profile_removed": True, "cleanup_confirmed": True, "first_task_id": "d" * 32,
                  "cancel_task_id": "e" * 32, "context_sha256": "f" * 64, "answer_sha256": "1" * 64,
                  "first_result": dict(result, joining="hierarchical_peer_synthesis")}
        core = dict(result, source_sha256="f" * 64, output_sha256="1" * 64, answer_complete=True,
                    exact_native_receipts_verified=True)
        workers = {"no_dispatch_before_consent": True, "observed_workers_ended": True,
                   "cancel_target_had_live_peer_worker": True, "real_fragment_peers": ["relay3", "relay4"],
                   "observed_synthesis_levels": [1]}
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
