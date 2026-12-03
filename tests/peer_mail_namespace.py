# SPDX-License-Identifier: GPL-3.0-only
"""Run the real peer Mail guest with disposable owner state and no outside network."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from smoke_thunderbird_stalwart import stage_thunderbird


def recovery_fixture(previous, current, destination):
    with zipfile.ZipFile(current) as candidate:
        major, minor, patch = (int(part) for part in json.loads(candidate.read("manifest.json"))["version"].split("."))
    with zipfile.ZipFile(previous) as retained, zipfile.ZipFile(destination, "x") as recovery:
        assert all(not name.upper().startswith("META-INF/") for name in retained.namelist())
        manifest = json.loads(retained.read("manifest.json"))
        manifest["version"] = f"{major}.{minor}.{patch + 1}"
        for member in retained.infolist():
            contents = json.dumps(manifest).encode() if member.filename == "manifest.json" else retained.read(member)
            recovery.writestr(member, contents)


def delivery_mounts(args, tmp):
    stalwart, core = (p.resolve(strict=True) for p in (args.stalwart, args.core_dir))
    assert stalwart.is_file() and (core / "volparossa").is_file()
    assert (core / "mailbox-provider-pair").is_file()
    store = tmp / "owner"
    store.mkdir(mode=0o700)
    # The shim loses one approved test response after the genuine owner server committed it.
    shim = tmp / "lost-import.mjs"
    shim.write_text("""const native = globalThis.fetch;
globalThis.fetch = async (url, options) => {
  const response = await native(url, options);
  if (typeof options.body === "string" && JSON.parse(options.body).methodCalls?.[0]?.[0] === "Email/import") {
    const reply = await response.json();
    if (reply.methodResponses?.[0]?.[1]?.created?.selected?.id) throw Error("synthetic lost response");
    return Response.json(reply);
  }
  return response;
};
""")
    mounts = (
        (ROOT / "packaging/systemd/store.json", "/usr/local/libexec/volparossa-mail/store.json"),
        (ROOT / "packaging/systemd/initialize-owner.py", "/usr/local/libexec/volparossa-mail/initialize-owner.py"),
        (core / "volparossa", "/trial/bin/volparossa"),
        (core / "mailbox-provider-pair", "/trial/bin/mailbox-provider-pair"),
        (stalwart, "/usr/local/libexec/volparossa-mail/stalwart"), (shim, "/trial/lost-import.mjs"),
    )
    return mounts, store


def run(args):
    draft = args.draft or args.compose or args.compose_review
    runtime = args.bundle_root.resolve(strict=True) if args.bundle_root else ROOT
    node = args.node.resolve(strict=True)
    assert os.geteuid() != 0 and node.is_file()
    with tempfile.TemporaryDirectory() as temp:
        tmp = Path(temp)
        pins = json.loads((ROOT / "third_party/thunderbird-extension-smoke.json").read_bytes())["runtime_inputs"]
        stage_thunderbird(args.thunderbird_archive.resolve(strict=True), tmp, pins)
        cmd = ["bwrap", "--die-with-parent", "--unshare-all", "--cap-drop", "ALL",
               "--ro-bind", "/usr", "/usr", "--ro-bind", "/etc", "/etc", "--proc", "/proc",
               "--dev", "/dev", "--tmpfs", "/tmp", "--dir", "/run", "--tmpfs", "/usr/local"]
        mounts = [(Path("/" + name), "/" + name) for name in ("bin", "lib", "lib64", "sbin")
                  if Path("/" + name).exists()]
        mounts.extend((
            (runtime / "integration/peer-mail", "/mail/integration/peer-mail"),
            (runtime / "integration/signal-mail", "/mail/integration/signal-mail"),
            (runtime / "extensions/volparossa-mail-host", "/mail/extensions/volparossa-mail-host"),
            (ROOT / "tests", "/mail/tests"),
            (ROOT / "scripts", "/mail/scripts"),
            (runtime / "scripts/peer_draft_install.py", "/mail/scripts/peer_draft_install.py"),
            (tmp / "thunderbird", "/opt/thunderbird"), (args.xvfb.resolve(strict=True), "/opt/Xvfb"),
            (node, "/trial/bin/node"),
        ))
        if not args.compose_review:
            servers, store = delivery_mounts(args, tmp)
            mounts.extend(servers)
        if draft:
            xpi = runtime / "volparossa-peer-draft.xpi"
            if not args.bundle_root:
                from peer_draft_install import package
                xpi = tmp / "peer-draft.xpi"
                package(xpi)
            mounts.append((xpi, "/opt/peer-draft.xpi"))
        if args.upgrade_from:
            previous = args.upgrade_from.resolve(strict=True)
            mounts.append((previous, "/opt/previous-paired-mail"))
            if args.managed_upgrade:
                recovery = tmp / "synthetic-recovery.xpi"
                recovery_fixture(previous / xpi.name, xpi, recovery)
                mounts.append((recovery, "/opt/synthetic-recovery.xpi"))
        if args.managed_feed:
            python = args.update_python.absolute()
            interpreter = python.resolve(strict=True).parents[1]
            venv = python.parent.parent
            assert (venv / "pyvenv.cfg").is_file() and (interpreter / "lib").is_dir()
            mounts.extend(((interpreter, str(interpreter)), (venv, str(venv)),
                           (args.managed_feed.resolve(strict=True), "/opt/managed-mail-feed")))
        guest = "thunderbird_peer_draft_guest.py" if draft else "peer_mail_guest.py"
        for source, dest in mounts:
            cmd.extend(("--ro-bind", str(source), dest))
        if args.managed_upgrade or args.managed_feed:
            policy = tmp / "thunderbird/distribution"
            policy.mkdir(mode=0o700, exist_ok=True)
            assert not policy.is_symlink() and not (policy / "policies.json").exists()
            cmd.extend(("--bind", str(policy), "/opt/thunderbird/distribution"))
        if not args.compose_review:
            cmd.extend(("--bind", str(store), "/var/lib/volparossa-mail"))
        cmd.extend(("--clearenv", "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "LANG", "C.UTF-8",
                    "--", "/usr/bin/python3", "-B", "/mail/tests/" + guest))
        if args.compose_review:
            cmd.append("--compose-review")
            if args.upgrade_from:
                cmd.append("--upgrade")
            if args.managed_upgrade:
                cmd.append("--managed-upgrade")
            if args.managed_feed:
                cmd.extend(("--managed-selector-python", str(python), "--managed-core-revision", args.managed_core_revision))
                if args.managed_recovery:
                    cmd.append("--managed-recovery")
        elif args.compose:
            cmd.append("--compose")
        timeout = 150 if args.upgrade_from else 100 if args.compose_review else 360 if args.compose else 300
        if args.managed_recovery:
            timeout = 240
        result = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, timeout=timeout,
                                preexec_fn=lambda: os.sched_setaffinity(0, sorted(os.sched_getaffinity(0))[:2]))
        receipt = json.loads(result.stdout)
        if args.managed_feed:
            assert receipt["running_profile_refused"] is True
            assert receipt["competing_start_refused_with_lock_intact"] is True
            assert receipt["stable_policy_installed_selected_xpi"] is True
            assert receipt["observed_startup_health_failure_and_recheck"] is True
            assert receipt["other_profile_health_refused"] is True
            assert receipt["preserved_draft_and_previous_package"] is True
            if args.managed_recovery:
                recovery = receipt["signed_recovery"]
                assert all(recovery[field] is True for field in (
                    "faulty_package_failed_startup",
                    "ordinary_update_refused_when_failed", "wrong_recovery_refused", "paused_recovery_resumed",
                    "pending_recovery_blocks_ordinary_update", "recovery_installed_and_healthy", "successor_installed_and_healthy",
                ))
                assert recovery["failed_release_sha256"] == recovery["recovery_for"]
                assert recovery["failed_release_sha256"] != receipt["release_sha256"]
            return receipt
        if args.compose_review:
            assert all(receipt[key] is True for key in
                       ("saved_local_review", "returned_to_main_review", "unpaired_send_disabled"))
            if args.managed_upgrade:
                assert receipt["policy_installed_exact_xpi"] is True
                assert receipt["higher_version_recovery_preserved_draft"] is True
            elif args.upgrade_from:
                assert receipt["upgrade_and_rollback_preserved_draft"] is True
            return receipt
        if draft:
            assert receipt["native_toolbar_and_send_clicked"] and receipt["fetched_messages"] == 1
            assert receipt["edited_and_saved_in_composer"] is args.compose
            assert receipt["filelink_refused_before_custody"] is args.compose
            ordinary = receipt["ordinary_smtp"]
            if args.compose:
                assert ordinary["received_with_installed_paired_addon"] is True and ordinary["no_peer_delivery"] is True
            else:
                assert ordinary is None
            return receipt
        assert receipt["provider_acks"] == 2 and receipt["same_email_after_restart"] is True
        assert receipt["native_inbox"]["inbox_message_id"] == "peer-test@example.test"
        assert receipt["native_inbox"]["message_body_displayed"] is True
        return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    kind = parser.add_mutually_exclusive_group()
    kind.add_argument("--compose", action="store_true", help="edit and save a new native Thunderbird draft before sending")
    kind.add_argument("--draft", action="store_true", help="select and send a local draft in native Thunderbird")
    kind.add_argument("--compose-review", action="store_true", help="check the native compose and saved draft reviews")
    parser.add_argument("--bundle-root", type=Path, help="unpacked Linux bundle with locked npm dependencies")
    parser.add_argument("--upgrade-from", type=Path, help="unpacked released Linux bundle used by the compose review")
    parser.add_argument("--managed-upgrade", action="store_true", help="use Thunderbird's local ExtensionSettings policy")
    parser.add_argument("--managed-feed", type=Path, help="verify and select the signed update inside the Thunderbird guest")
    parser.add_argument("--update-python", type=Path, help="runner-local Python with verified update dependencies")
    parser.add_argument("--managed-core-revision", help="enrolled Core source revision for the signed guest trial")
    parser.add_argument("--managed-recovery", action="store_true", help="exercise signed recovery after native health failure")
    for name in ("node", "thunderbird-archive", "xvfb"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--stalwart", type=Path)
    parser.add_argument("--core-dir", type=Path)
    args = parser.parse_args()
    if not args.compose_review and (args.stalwart is None or args.core_dir is None):
        parser.error("--stalwart and --core-dir are required for delivery trials")
    if args.upgrade_from and (not args.compose_review or not args.bundle_root):
        parser.error("--upgrade-from requires --compose-review and --bundle-root")
    if args.managed_upgrade and not args.upgrade_from:
        parser.error("--managed-upgrade requires --upgrade-from")
    if args.managed_feed or args.update_python or args.managed_core_revision:
        if not (args.managed_feed and args.update_python and args.managed_core_revision and args.upgrade_from) or args.managed_upgrade:
            parser.error("the managed selector requires the feed, Python, Core revision and original package")
    if args.managed_recovery and not args.managed_feed:
        parser.error("--managed-recovery requires --managed-feed")
    print(json.dumps(run(args), sort_keys=True))
