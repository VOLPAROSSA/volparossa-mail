# SPDX-License-Identifier: GPL-3.0-only

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

SHA256 = re.compile(r"[0-9a-f]{64}")
TASK = re.compile(r"[0-9a-f]{32}")


class ProofMismatch(ValueError):
    pass


class PeerObserver:
    def __init__(self, directory: Path) -> None:
        if directory.is_symlink() or not directory.is_dir() or any(directory.iterdir()):
            raise ProofMismatch("peer observer needs a fresh directory")
        self.directory = directory

    def mark(self, name: str, event: str) -> None:
        with tempfile.NamedTemporaryFile(dir=self.directory) as staged:
            staged.write(json.dumps({"version": 1, "event": event}).encode())
            staged.flush()
            os.link(staged.name, self.directory / name)

    def authorized(self, name: str, event: str) -> bool:
        try:
            value = read_record(self.directory / name, limit=16_384)
        except (FileNotFoundError, PermissionError):
            return False
        if type(value.get("version")) is not int or value != {"version": 1, "event": event}:
            raise ProofMismatch("unexpected peer observer decision")
        return True


def read_record(path: Path, *, limit: int = 1_048_576) -> dict:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ProofMismatch("invalid proof record")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ProofMismatch("proof record exceeds its size bound")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ProofMismatch("proof record must be an object")
    return value


def check_peer_join(native: dict, core: dict, workers: dict) -> None:
    if (native.get("broker") != "core-public-service"
            or not all(native.get(key) is True for key in ("passed", "native_answer", "native_cancel",
                                                           "profile_removed", "cleanup_confirmed"))):
        raise ProofMismatch("installed Thunderbird did not complete the public service scenario")
    first, cancelled = (native.get(key) for key in ("first_task_id", "cancel_task_id"))
    if any(not isinstance(value, str) or not TASK.fullmatch(value) for value in (first, cancelled)) or first == cancelled:
        raise ProofMismatch("cancellation did not target a separate task")
    if not all(core.get(key) is True for key in ("execution_complete", "answer_complete",
                                                "exact_native_receipts_verified")):
        raise ProofMismatch("Core did not verify complete native peer receipts")
    if not all(workers.get(key) is True for key in ("no_dispatch_before_consent", "observed_workers_ended",
                                                   "cancel_target_had_live_peer_worker")):
        raise ProofMismatch("Core did not observe the peer consent and cleanup boundaries")
    peers = workers.get("real_fragment_peers")
    if not isinstance(peers, list) or not all(isinstance(peer, str) for peer in peers) or len(set(peers)) != 2:
        raise ProofMismatch("Core did not observe two independent fragment peers")

    displayed = native.get("first_result")
    if (not isinstance(displayed, dict) or displayed.get("execution_complete") is not True
            or displayed.get("joining") != "hierarchical_peer_synthesis"):
        raise ProofMismatch("Thunderbird did not retain the completed result")
    for app_key, core_key in (("context_sha256", "source_sha256"), ("answer_sha256", "output_sha256")):
        value = native.get(app_key)
        if not isinstance(value, str) or not SHA256.fullmatch(value) or value != core.get(core_key):
            raise ProofMismatch(f"native and Core receipts disagree on {app_key}")
    manifest = displayed.get("source_manifest_id")
    if not isinstance(manifest, str) or not SHA256.fullmatch(manifest) or manifest != core.get("source_manifest_id"):
        raise ProofMismatch("native and Core receipts disagree on source_manifest_id")
    for field in ("package_count", "total_parts", "synthesis_levels"):
        if type(displayed.get(field)) is not int or displayed[field] < 1 or displayed[field] != core.get(field):
            raise ProofMismatch(f"native and Core receipts disagree on {field}")
    levels = workers.get("observed_synthesis_levels")
    if (not isinstance(levels, list) or not all(type(level) is int for level in levels)
            or len(set(levels)) != displayed["synthesis_levels"]):
        raise ProofMismatch("Core did not observe a worker at every synthesis level")
    for field in ("provider_keys", "selected_provider_keys"):
        if field not in core and field == "selected_provider_keys":
            continue
        providers = displayed.get(field)
        expected = core.get(field)
        if (not isinstance(providers, list) or len(providers) != 2
                or any(not isinstance(key, str) or not SHA256.fullmatch(key) for key in providers)
                or len(set(providers)) != 2 or not isinstance(expected, list)
                or not all(isinstance(key, str) for key in expected) or sorted(providers) != sorted(expected)):
            raise ProofMismatch(f"native and Core receipts disagree on {field}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Join verified Core peer receipts to a Thunderbird public AI result")
    parser.add_argument("native_receipt", type=Path)
    parser.add_argument("verified_core_result", type=Path)
    parser.add_argument("core_worker_observations", type=Path)
    args = parser.parse_args()
    check_peer_join(*(read_record(path) for path in
                      (args.native_receipt, args.verified_core_result, args.core_worker_observations)))
    print(json.dumps({"native_core_peer_receipts_match": True}))
