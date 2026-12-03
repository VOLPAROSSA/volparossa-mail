# SPDX-License-Identifier: GPL-3.0-only

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

from securesystemslib.signer import CryptoSigner
from tuf.api.metadata import MetaFile, Metadata, Root, Snapshot, TargetFile, Targets, Timestamp

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from mail_update import TARGET


class MailFeedFixture:
    def __init__(self, directory: Path, source: str, core: str):
        self.source = source
        self.core = core
        self.feed = directory / "feed"
        self.metadata = self.feed / "metadata"
        self.targets = self.feed / "targets"
        self.metadata.mkdir(mode=0o700, parents=True)
        self.targets.mkdir(mode=0o700)
        self.bootstrap = directory / "root.json"
        self.signers = {role: CryptoSigner.generate_ed25519() for role in ("root", "targets", "snapshot", "timestamp")}
        self.expiry = datetime.now(timezone.utc) + timedelta(days=1)
        root = Root(version=1, expires=self.expiry)
        for role, signer in self.signers.items():
            root.add_key(signer.public_key, role)
        self.bootstrap.write_bytes(self.signed(root, "root"))

    def signed(self, payload, role, signer=None):
        signed = Metadata(payload)
        signed.sign(signer if signer is not None else self.signers[role])
        return signed.to_bytes()

    def publish(self, version, sequence, package, *, core=None, expired=False, target_signer=None, managed_protocol=None):
        target = TargetFile.from_data(TARGET, package, ["sha256"])
        target.unrecognized_fields["custom"] = dict(
            sequence=sequence, source_revision=self.source, core_revision=self.core if core is None else core,
        )
        if managed_protocol is not None:
            target.unrecognized_fields["custom"]["managed_protocol"] = managed_protocol
        path = self.targets / f"{target.hashes['sha256']}.{TARGET}"
        path.write_bytes(package)
        targets = self.signed(Targets(version, expires=self.expiry, targets={TARGET: target}), "targets", target_signer)
        (self.metadata / f"{version}.targets.json").write_bytes(targets)
        snapshot = self.signed(
            Snapshot(version, expires=self.expiry, meta={"targets.json": MetaFile.from_data(version, targets, ["sha256"])}),
            "snapshot",
        )
        (self.metadata / f"{version}.snapshot.json").write_bytes(snapshot)
        expiry = self.expiry - timedelta(days=2) if expired else self.expiry
        timestamp = self.signed(
            Timestamp(version, expires=expiry, snapshot_meta=MetaFile.from_data(version, snapshot, ["sha256"])),
            "timestamp",
        )
        (self.metadata / "timestamp.json").write_bytes(timestamp)
        return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Create a synthetic signed Mail feed for an isolated CI trial")
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--core-revision", required=True)
    parser.add_argument("--authorize-managed", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(mode=0o700)
    feed = MailFeedFixture(args.output, args.source_revision, args.core_revision)
    feed.publish(1, 1, args.bundle.read_bytes(), managed_protocol=1 if args.authorize_managed else None)
