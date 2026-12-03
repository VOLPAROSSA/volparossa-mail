# SPDX-License-Identifier: GPL-3.0-only

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import shlex
import socket
import struct
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests/update"))
from mail_update import MAX_FEED_BYTES, PEER_FEED_NAME, PEER_FEED_TYPE
from mail_update_feed import ExpectedRelease, prepare_feed
from peer_draft_install import XPI_NAME, prepare_verified_bundle, update_members
from mail_managed_install import enroll
from mail_feed_fixture import MailFeedFixture

PUBLISHER = "c" * 64
CORE_REVISION = "a" * 40
SOURCE_REVISION = "b" * 40
SYNTHETIC_DRAFT = b"Subject: Timer preservation trial\r\n\r\nSaved owner draft.\r\n"


def prepare(work: Path, package: Path, modules: Path, node: Path) -> None:
    work.mkdir(mode=0o700)
    raw = package.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    managed = work / "managed"
    managed.mkdir(mode=0o700)
    (managed / "current").mkdir(mode=0o700)
    current = managed / "current/package"
    prepare_verified_bundle(package, current, digest, len(raw))
    xpi = current / XPI_NAME
    original = xpi.read_bytes()
    xpi.unlink()
    with zipfile.ZipFile(io.BytesIO(original)) as source, zipfile.ZipFile(xpi, "x") as prior:
        for member in source.infolist():
            data = source.read(member)
            if member.filename == "manifest.json":
                data = json.dumps({**json.loads(data), "version": "0.1.6"}).encode()
            prior.writestr(member, data)
    xpi.chmod(0o400)
    shutil.copytree(modules, managed / "node_modules")
    profile = work / "profile"
    profile.mkdir(mode=0o700)
    (profile / "saved-draft.eml").write_bytes(SYNTHETIC_DRAFT)
    policy = work / "policies.json"
    policy.write_text(json.dumps({"policies": {"ExtensionSettings": {
        "volparossa-peer-draft@volparossa.local": {"installation_mode": "normal_installed",
            "install_url": xpi.as_uri(), "updates_disabled": True}}}}))
    policy.chmod(0o600)
    subprocess.run([sys.executable, "-I", "-B", current / "scripts/peer_draft_install.py",
                    "register", "--node", node], stdout=subprocess.DEVNULL, check=True, timeout=15)
    enroll(managed, profile, policy)
    authority = work / "authority"
    feed = MailFeedFixture(authority, SOURCE_REVISION, CORE_REVISION)
    feed.bootstrap.chmod(0o600)
    for version, percentage in ((1, 0), (2, 100)):
        feed.publish(version, 1, raw, managed_protocol=1, rollout_percent=percentage)
        expected = ExpectedRelease(CORE_REVISION, SOURCE_REVISION, 1, percentage, digest, None)
        prepare_feed(feed.bootstrap, feed.feed, work / f"feed-{percentage}.zip", expected)
    core = work / "synthetic-core"
    core.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + " -I -B " +
                    shlex.quote(str(Path(__file__).resolve())) + ' "$@"\n')
    core.chmod(0o700)
    config = {"trusted_root": str(feed.bootstrap), "state": str(work / "state"),
              "managed_root": str(managed), "core_cli": str(core),
              "control_socket": str(work / "control.sock"), "publisher_key": PUBLISHER,
              "min_feed_revision": 4, "core_revision": CORE_REVISION, "min_sequence": 1}
    destination = Path.home() / ".config/volparossa/mail-update.json"
    destination.parent.mkdir(mode=0o700, parents=True)
    destination.write_text(json.dumps(config))
    destination.chmod(0o600)
    (work / "before.json").write_text(json.dumps({"archive_sha256": digest,
        "prior_xpi_sha256": hashlib.sha256(xpi.read_bytes()).hexdigest(),
        "policy": policy.read_text(), "registration": (Path.home() /
        ".mozilla/native-messaging-hosts/org.volparossa.peer_mail.json").read_text()}))


def serve(work: Path) -> None:
    path = work / "control.sock"
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(path))
        path.chmod(0o600)
        server.listen(1)
        server.settimeout(90)
        (work / "server-ready").touch()
        for revision, percentage in enumerate((0, 100), 4):
            with server.accept()[0] as connection:
                connection.settimeout(10)
                request = b"synthetic-mail-timer-feed\n"
                assert receive_exact(connection, len(request)) == request
                payload = (work / f"feed-{percentage}.zip").read_bytes()
                connection.sendall(struct.pack("!QQ", revision, len(payload)) + payload)
            with (work / "requests.jsonl").open("a") as record:
                record.write(json.dumps({"revision": revision, "rollout_percent": percentage}) + "\n")


def receive_exact(stream: socket.socket, size: int) -> bytes:
    result = bytearray()
    while len(result) < size:
        chunk = stream.recv(min(65536, size - len(result)))
        assert chunk, "synthetic feed transport ended early"
        result.extend(chunk)
    return bytes(result)


def synthetic_core() -> None:
    parser = argparse.ArgumentParser()
    for name in ("control-socket", "publisher-key", "name", "min-revision", "cache",
                 "expected-content-type", "max-object-bytes", "quota-bytes", "local-output"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("operation", choices=["content"])
    parser.add_argument("subcommand", choices=["fetch-name"])
    args = parser.parse_args()
    assert args.publisher_key == PUBLISHER and args.name == PEER_FEED_NAME
    assert args.expected_content_type == PEER_FEED_TYPE and args.min_revision == "4"
    assert int(args.max_object_bytes) == int(args.quota_bytes) == MAX_FEED_BYTES
    cache = Path(args.cache)
    cache.mkdir(mode=0o700)
    (cache / "synthetic-cache-entry").write_text("disposable feed cache")
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(15)
        connection.connect(args.control_socket)
        connection.sendall(b"synthetic-mail-timer-feed\n")
        revision, length = struct.unpack("!QQ", receive_exact(connection, 16))
        assert revision >= int(args.min_revision) and 0 < length <= MAX_FEED_BYTES
        payload = receive_exact(connection, length)
    with Path(args.local_output).open("xb") as output:
        os.fchmod(output.fileno(), 0o600)
        output.write(payload)
    print(json.dumps({"operation": "named_content_download", "publisher_key": PUBLISHER,
        "name": PEER_FEED_NAME, "local_delivery": True, "local_output": args.local_output,
        "origin_authenticated": False, "origin_body_bytes": 0, "revision": revision,
        "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}))


def verify(work: Path, package: Path, phase: str) -> None:
    report = json.loads((work / "state/last-attempt.json").read_bytes())
    before = json.loads((work / "before.json").read_bytes())
    current = work / "managed/current/package"
    requests = [json.loads(line) for line in (work / "requests.jsonl").read_text().splitlines()]
    assert (work / "profile/saved-draft.eml").read_bytes() == SYNTHETIC_DRAFT
    assert (work / "policies.json").read_text() == before["policy"]
    registration = Path.home() / ".mozilla/native-messaging-hosts/org.volparossa.peer_mail.json"
    assert registration.read_text() == before["registration"]
    assert (work / "state/last-attempt.json").stat().st_mode & 0o777 == 0o600
    match phase:
        case "deferred":
            assert report == {"state": "deferred", "reason": "outside_rollout"}
            assert requests == [{"revision": 4, "rollout_percent": 0}]
            assert hashlib.sha256((current / XPI_NAME).read_bytes()).hexdigest() == before["prior_xpi_sha256"]
        case "selected":
            assert report == {"state": "selected", "sha256": before["archive_sha256"]}
            assert requests == [{"revision": 4, "rollout_percent": 0}, {"revision": 5, "rollout_percent": 100}]
            contents = update_members(package.read_bytes())
            for name, expected in contents.items():
                assert (current / name).read_bytes() == expected, name
            previous = work / ("managed/previous-for-" + before["archive_sha256"]) / "package"
            assert hashlib.sha256((previous / XPI_NAME).read_bytes()).hexdigest() == before["prior_xpi_sha256"]
            print(json.dumps({"synthetic_core_unix_transport": True, "timer_rollout_deferred": True,
                "timer_selected_exact_package": True, "saved_draft_and_registration_preserved": True,
                "operator_feed_export": True, "archive_sha256": before["archive_sha256"], "feed_requests": len(requests),
                "feed_revisions": [request["revision"] for request in requests]}))


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:2] == ["--control-socket"]:
        synthetic_core()
    else:
        options = argparse.ArgumentParser()
        options.add_argument("mode", choices=["prepare", "serve", "verify"])
        options.add_argument("work", type=Path)
        options.add_argument("--package", type=Path)
        options.add_argument("--modules", type=Path)
        options.add_argument("--node", type=Path)
        options.add_argument("--phase", choices=["deferred", "selected"])
        selected = options.parse_args()
        match selected.mode:
            case "prepare":
                assert selected.package and selected.modules and selected.node
                prepare(selected.work, selected.package, selected.modules, selected.node)
            case "serve":
                serve(selected.work)
            case "verify":
                assert selected.package and selected.phase
                verify(selected.work, selected.package, selected.phase)
