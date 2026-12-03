# SPDX-License-Identifier: GPL-3.0-only

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import zipfile

from securesystemslib.signer import CryptoSigner
from tuf.api.metadata import MetaFile, Metadata, Root, Snapshot, TargetFile, Targets, Timestamp

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from mail_update import TARGET
from peer_draft_install import HOST_MEMBER, XPI_NAME, update_members, write_bundle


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

    def publish(self, version, sequence, package, *, core=None, expired=False, target_signer=None,
                managed_protocol=None, recovery_for=None, rollout_percent=None, destination=None):
        metadata, target_directory = self.metadata, self.targets
        if destination is not None:
            metadata, target_directory = destination / "metadata", destination / "targets"
            metadata.mkdir(mode=0o700, parents=True)
            target_directory.mkdir(mode=0o700)
        target = TargetFile.from_data(TARGET, package, ["sha256"])
        target.unrecognized_fields["custom"] = dict(
            sequence=sequence, source_revision=self.source, core_revision=self.core if core is None else core,
        )
        if managed_protocol is not None:
            target.unrecognized_fields["custom"]["managed_protocol"] = managed_protocol
        if recovery_for is not None:
            target.unrecognized_fields["custom"]["recovery_for"] = recovery_for
        if rollout_percent is not None:
            target.unrecognized_fields["custom"]["rollout_percent"] = rollout_percent
        path = target_directory / f"{target.hashes['sha256']}.{TARGET}"
        path.write_bytes(package)
        targets = self.signed(Targets(version, expires=self.expiry, targets={TARGET: target}), "targets", target_signer)
        (metadata / f"{version}.targets.json").write_bytes(targets)
        snapshot = self.signed(
            Snapshot(version, expires=self.expiry, meta={"targets.json": MetaFile.from_data(version, targets, ["sha256"])}),
            "snapshot",
        )
        (metadata / f"{version}.snapshot.json").write_bytes(snapshot)
        expiry = self.expiry - timedelta(days=2) if expired else self.expiry
        timestamp = self.signed(
            Timestamp(version, expires=expiry, snapshot_meta=MetaFile.from_data(version, snapshot, ["sha256"])),
            "timestamp",
        )
        (metadata / "timestamp.json").write_bytes(timestamp)
        return path


def higher_version_bundle(package: bytes, increment: int, *, faulty: bool = False) -> bytes:
    contents = update_members(package)
    revised = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(contents[XPI_NAME])) as original, zipfile.ZipFile(revised, "w") as xpi:
        manifest = json.loads(original.read("manifest.json"))
        version = manifest["version"].split(".")
        version[-1] = str(int(version[-1]) + increment)
        manifest["version"] = ".".join(version)
        for member in original.infolist():
            data = json.dumps(manifest).encode() if member.filename == "manifest.json" else original.read(member)
            xpi.writestr(member, data)
    contents[XPI_NAME] = revised.getvalue()
    if faulty:
        contents["integration/signal-mail/protocol.mjs"] += b"\nthrow new Error('synthetic runtime fault');\n"
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        sources = {}
        for name, data in contents.items():
            path = root / name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_bytes(data)
            sources[name] = path
        archive = root / "synthetic-higher-version.tar.gz"
        write_bundle(archive, sources, root / HOST_MEMBER)
        return archive.read_bytes()


def publish_recovery_offers(feed: MailFeedFixture, package: bytes) -> None:
    faulty = higher_version_bundle(package, 1, faulty=True)
    failed_digest = hashlib.sha256(faulty).hexdigest()
    offers = (("faulty", None), ("normal", None), ("wrong-recovery", "0" * 64),
              ("recovery", failed_digest), ("successor", None))
    inventory = {}
    for increment, (name, recovery_for) in enumerate(offers, 1):
        candidate = faulty if name == "faulty" else higher_version_bundle(package, increment)
        feed.publish(increment + 1, increment + 1, candidate,
                     managed_protocol=1, recovery_for=recovery_for,
                     destination=feed.bootstrap.parent / "offers" / name)
        xpi_bytes = update_members(candidate)[XPI_NAME]
        with zipfile.ZipFile(io.BytesIO(xpi_bytes)) as xpi:
            version = json.loads(xpi.read("manifest.json"))["version"]
        inventory[name] = {"sha256": hashlib.sha256(candidate).hexdigest(),
                           "xpi_sha256": hashlib.sha256(xpi_bytes).hexdigest(), "addon_version": version,
                           "sequence": increment + 1, "recovery_for": recovery_for}
    (feed.bootstrap.parent / "recovery-offers.json").write_text(json.dumps(inventory, sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Create a synthetic signed Mail feed for an isolated CI trial")
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--core-revision", required=True)
    parser.add_argument("--authorize-managed", action="store_true")
    parser.add_argument("--recovery-offers", action="store_true")
    args = parser.parse_args()
    if args.recovery_offers and not args.authorize_managed:
        parser.error("--recovery-offers requires --authorize-managed")
    args.output.mkdir(mode=0o700)
    feed = MailFeedFixture(args.output, args.source_revision, args.core_revision)
    feed.publish(1, 1, args.bundle.read_bytes(), managed_protocol=1 if args.authorize_managed else None)
    if args.recovery_offers:
        publish_recovery_offers(feed, args.bundle.read_bytes())
