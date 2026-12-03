# Upgrade paired Mail on Linux from 0.1.2

Keep the original package directory and use a separate directory for the new version.
The host registration is shared by the Thunderbird profiles of this Linux
account. Schedule the change for all profiles that use it. A profile still
using the 0.1.2 add-on has the older review screen. Update every affected
profile before using paired Mail again.

The existing Thunderbird profile, address book, Signal profiles and pickup
journals stay at their current paths. This also applies to private directories
you created inside the original package directory.

## Prepare the new package

Verify and extract the new archive into an owner-controlled directory.
Install and verify its Node dependency using the [Linux installation guide](paired-mail-linux.md).
Stop at the registration command. This upgrade uses the same Node executable
already registered for 0.1.2.

Close Thunderbird and stop any paired Mail send or pickup command still using
the package. Keep Stalwart, the owner mailbox and Core in their normal state.
Use absolute paths to the two unpacked packages in the following commands.

```sh
old=/absolute/path/to/volparossa-paired-mail-0.1.2
new=/absolute/path/to/new-volparossa-paired-mail
directory="$HOME/.mozilla/native-messaging-hosts"
manifest="$directory/org.volparossa.peer_mail.json"
runtime="$directory/org.volparossa.peer_mail.node"
test -f "$manifest" && test ! -L "$manifest" && test -L "$runtime" &&
  node=$(readlink -f -- "$runtime") &&
  python3 -m json.tool "$manifest" &&
  "$node" --version
```

Check that the manifest is your regular registration file, its `path` points
to `integration/peer-mail/thunderbird-host.py` inside `$old`, and its only
allowed extension is `volparossa-peer-draft@volparossa.local`. Check that the
Node version matches the installation guide.

## Switch the host and add-on

Use the new package's installer in the same shell. It writes the rollback
receipt before replacing the native host registration in one operation. It
keeps the existing Node binding. Repeat the command with the same receipt if
the switch was interrupted.

```sh
backup=$(mktemp -d "$directory/paired-registration.XXXXXXXX")/switch.json
printf 'Rollback receipt %s\n' "$backup"
python3 -B "$new/scripts/peer_draft_install.py" upgrade-host --from-package "$old" --backup "$backup"
```

Keep the receipt and both package directories until you have verified the
upgrade. If registration fails after the receipt was written, use the restore
procedure with the same receipt.

Open the existing Thunderbird profile and choose **Install Add-on From File**
in Add-ons Manager. Select `$new/volparossa-peer-draft.xpi`. Check that the
installed version matches the release. Reopen a saved draft in the existing
profile and check the displayed recipient and action. For an earlier private
delivery, choose **Check private delivery** on the exact same saved draft.
Start pickup again from the new package using the original profile and journal
paths.

## Restore 0.1.2

If the upgrade fails or you need to return to 0.1.2, close Thunderbird and
stop the paired Mail commands first. Use the new package's installer with the
same receipt. Restore accepts only the recorded registrations and checks the
existing Node binding before replacing the manifest.

```sh
python3 -B "$new/scripts/peer_draft_install.py" restore-host --backup "$backup"
```

Confirm that the restored registration points into `$old`. Restore
`$old/volparossa-peer-draft.xpi` from Add-ons Manager in every affected
Thunderbird profile and check that each is back on 0.1.2 before using paired
Mail again. Reopen the saved draft and use the original private paths when
resuming pickup from the 0.1.2 package.

The native upgrade trials to [0.1.3](https://github.com/VOLPAROSSA/volparossa-mail/actions/runs/47008386305)
and [0.1.4](https://github.com/VOLPAROSSA/volparossa-mail/actions/runs/47013372549)
verified package checksums, reopened the same synthetic draft after upgrading
and after rolling back to 0.1.2, and confirmed that the pairing, saved delivery
state, Node binding and unrelated host registration were preserved.

## Verified update staging in development

The staging tool reads a TUF repository already retrieved into a local
directory. It verifies the package for the Linux x86-64 paired Mail alpha.
Keep the separately provisioned trusted root
outside the retrieved feed. The feed contains TUF `metadata/` and `targets/`
directories. The signed target
`volparossa-paired-mail-linux-x86_64-alpha.tar.gz` carries a release sequence,
Mail source revision and compatible Core revision. Supply the currently
installed Core revision and the locally trusted minimum release sequence.
[TUF client's verification workflow](https://theupdateframework.readthedocs.io/en/stable/api/tuf.ngclient.updater.html)

The isolated CI trial uses Python 3.12 and the hashed dependencies in
`tests/update/requirements.txt`. Run the following in that disposable
environment with its provisioned root and signed fixture.

```sh
python -I -B scripts/mail_update.py \
  --trusted-root "$TRUSTED_ROOT" --feed "$UPDATE_FEED" --state "$UPDATE_STATE" \
  --core-revision "$CORE_REVISION" --min-sequence "$MINIMUM_MAIL_SEQUENCE"
```

The package and its receipt are written to the owner-only state directory.
Keep that directory to preserve the trusted metadata and release sequence.
With `--prepare-package`, the same command validates the verified archive's
file layout and the Thunderbird add-on's identity and permissions. It returns
the prepared directory under `packages/` in the update state, with filenames
and executable permissions set by the installed updater. Keep the directory
returned in the successful `prepared` result intact for future verification.
Copy it into a separate deployment directory before provisioning the runtime
and following the manual upgrade procedure above.

The peer intake path asks a compatible Core client to retrieve the
`volparossa-mail-linux-x86_64-alpha-update` publication. It takes an explicit
Core publisher key and a minimum publication revision. This Core publication
uses media type `application/vnd.volparossa.mail-tuf+zip` and contains the feed
as a ZIP with stored regular files directly under `metadata/` and `targets/`.
Use a single-disk archive without ZIP64 or archive comments.
The Core publisher authorizes transport. The separately provisioned TUF root
authorizes the Mail release.

```sh
python -I -B scripts/mail_update.py \
  --trusted-root "$TRUSTED_ROOT" --state "$UPDATE_STATE" \
  --core-revision "$CORE_REVISION" --min-sequence "$MINIMUM_MAIL_SEQUENCE" \
  --peer-publisher "$FEED_PUBLISHER_KEY" --peer-min-revision "$MINIMUM_FEED_REVISION" \
  --core-cli "$CORE_CLI" --control-socket "$CORE_CONTROL_SOCKET" --peer-cache "$FEED_CACHE"
```

Core must support the named download options `--expected-content-type` and
`--max-object-bytes`. Supply a new agent cache path or pass
`--reuse-peer-cache` to reopen the same cache. Provision the trusted release
root independently of the Core feed. Use the manual upgrade above for the
published Linux alpha.

## Prepare a signed rollout for Core

Start with the separately authorized TUF repository and public trust root.
Use the approved package checksum, Mail and Core source revisions, release
sequence and rollout percentage from the release decision. The owner of
the release signs that policy in TUF. Keep the TUF signing keys outside
the feed and the Core publisher's transport credentials separate.

```sh
receipt=$(python -I -B scripts/mail_update_feed.py \
  --trusted-root "$TRUSTED_ROOT" --feed "$SIGNED_TUF_REPOSITORY" \
  --output "$PEER_FEED_ZIP" --archive-sha256 "$APPROVED_ARCHIVE_SHA256" \
  --mail-revision "$MAIL_REVISION" --core-revision "$CORE_REVISION" \
  --sequence "$RELEASE_SEQUENCE" --rollout-percent "$ROLLOUT_PERCENT")
```

For signed recovery, include `--recovery-for "$FAILED_ARCHIVE_SHA256"`.
The exporter packs the metadata and target read by the TUF client, verifies
the resulting ZIP and checks that the signed archive can be prepared
for Thunderbird. It creates a new file under the release operator's
directory and reports the ZIP's `feed_sha256`. Keep that digest alongside
the approved application archive's separate `archive_sha256`.

After authorization to distribute the offer, use its exact ZIP digest
when creating the named Core publication. Increase the Core feed revision
for each new signed feed, including a rollout percentage change for the same
Mail release sequence.

```sh
feed_sha256=$(printf '%s\n' "$receipt" | jq -er '.feed_sha256')
volparossa --control-socket "$CORE_CONTROL_SOCKET" content publish \
  --name volparossa-mail-linux-x86_64-alpha-update \
  --content-type application/vnd.volparossa.mail-tuf+zip \
  --input "$PEER_FEED_ZIP" --expected-input-sha256 "$feed_sha256" \
  --revision "$FEED_REVISION" --lifetime-seconds "$PUBLICATION_LIFETIME" \
  --expected-publisher-key "$FEED_PUBLISHER_KEY" \
  --identity "$PUBLISHER_IDENTITY" --passphrase-file "$PUBLISHER_PASSPHRASE_FILE" \
  --manifest "$PUBLICATION_MANIFEST" --cache "$PUBLISHER_CACHE"
volparossa --control-socket "$CORE_CONTROL_SOCKET" content custody deposit \
  --manifest "$PUBLICATION_MANIFEST" --cache "$PUBLISHER_CACHE" \
  --identity "$PUBLISHER_IDENTITY" --passphrase-file "$PUBLISHER_PASSPHRASE_FILE" \
  --provider-key "$ENROLLED_CUSTODY_PROVIDER"
```

Verify the custody receipt and retrieve the publication through an
independent Core client before opening the rollout. Enrolled Mail clients
use the Core publisher key for transport and their existing TUF root for
release verification.

## Select an update for an enrolled Thunderbird installation

The managed selection command is available from the source updater on Linux.
Use a private installation directory dedicated to the managed Thunderbird
profile. Put the verified initial paired Mail package under
`current/package/`. Register its native host from that path and provision
the locked Signal dependencies in the installation directory's shared
`node_modules/`. To provision them, copy the package's Signal
`package.json` and `package-lock.json` into that directory and run the
locked npm installation there under `umask 077`. Check the native module
digest as in the paired Mail installation guide, using the shared path.

In the enrolled Thunderbird installation's `distribution/policies.json`,
configure `ExtensionSettings` for `volparossa-peer-draft@volparossa.local`
with `installation_mode` set to `normal_installed`, `updates_disabled`
set to `true`, and `install_url` set to the absolute `file:` URL for
`current/package/volparossa-peer-draft.xpi`. Use a single managed profile
on a local filesystem with POSIX locks, with this native host registration.
Close Thunderbird and stop any other
paired send or pickup using the managed package before selecting an update.
[Thunderbird policy reference](https://thunderbird.github.io/policy-templates/policies/release/#extensionsettings-extension-management)

Enroll that profile and policy once from the source updater.

```sh
python -I -B scripts/mail_managed_install.py --root "$MANAGED_MAIL" \
  --profile "$THUNDERBIRD_PROFILE" --policy "$THUNDERBIRD_POLICY"
```

Use the staging command above with `--managed-root "$MANAGED_MAIL"`.
The command uses the recorded profile and policy. After acquiring Thunderbird's
POSIX lock it accepts the `+PID` companion link Mozilla defines for that lock.
A symlink-only lock or an unrecognized lock still stops selection. To enroll an
already managed-capable initial package, use the same signed release to record its verified
bytes before opening Thunderbird. The updater locks the profile, verifies
the release and shared runtime, and requires the signed target to enroll
`managed_protocol` version `1`. It atomically exchanges the package
directory. It returns a `selected` result. Thunderbird installs the add-on
through its policy when the profile next starts. The host checks that the
loaded add-on version matches the selected package before handling a draft.
[Mozilla profile locking](https://raw.githubusercontent.com/mozilla-firefox/firefox/main/toolkit/profile/nsProfileLock.cpp)
· [Linux atomic directory exchange](https://dyn.manpages.debian.org/trixie/manpages-dev/renameat.2.en.html)

An owner can pause managed selection by placing a file named `paused` in
the managed installation directory. The old package is retained in
`previous-for-<sha256>`. Once the selected add-on supports startup checks
(0.1.7 and later), it must pass its check before an ordinary update can be
selected. A compatible recovery offer must carry `recovery_for` in the signed
target metadata with the exact selected archive's SHA-256. The updater
requires a failed check for that archive, a higher release sequence and a
higher add-on version. The recovery uses the same profile and retains the
failed package with its check result. The shared Signal runtime must be in
place before selection. The pause marker also stops recovery.

Use this command to read the current selection and the last local startup check.

```sh
python -I -B scripts/mail_managed_install.py --root "$MANAGED_MAIL" --status
```

The selected add-on reports to its registered native host during startup.
The host verifies that the launching Thunderbird process holds the enrolled
profile's POSIX lock. It compares the selected and installed add-on bytes to
the release record and runs an in-memory Signal check using the enrolled runtime. The
status shows `selected` until that release has a check result, then reports
`health_check_passed` or `health_check_failed` with its check time. `paused`
reports the owner's independent pause control. The check uses synthetic
keys in memory.

## Schedule updates for an enrolled profile

The optional systemd user timer retrieves the signed package through the
enrolled Core publisher. A scheduled selection requires `managed_protocol`
version `1` and an integer `rollout_percent` in the signed target metadata.
Clients keep a private rollout cohort. A percentage of `0` holds new
selections, and `100` admits every cohort. A newer TUF metadata version may
change the percentage for the same release sequence while preserving the
archive, Core revision and recovery target. Installed releases keep their
current selection when the rollout percentage changes. The owner pause,
profile lock, health gate and signed recovery rules apply to the timer.

On the enrolled owner account, provision the authorized updater snapshot
and its locked Python dependencies at the user unit's fixed location.

```bash
updater="$HOME/.local/lib/volparossa-mail-update"
install -d -m 0700 "$updater/scripts" "$HOME/.config/systemd/user" "$HOME/.config/volparossa"
python3.12 -m venv "$updater/python"
"$updater/python/bin/python" -m pip install --only-binary=:all: --require-hashes -r tests/update/requirements.txt
install -m 0644 scripts/{mail_update_tick,mail_update,mail_managed_install,peer_draft_install,mail_core_socket}.py "$updater/scripts/"
install -m 0644 packaging/systemd/user/volparossa-mail-update.{service,timer} "$HOME/.config/systemd/user/"
```

Write `$HOME/.config/volparossa/mail-update.json` with mode `0600`. Use the
enrolled paths and release values for the same owner account.

```json
{
  "trusted_root": "/home/alex/.config/volparossa/mail-update-root.json",
  "state": "/home/alex/.local/state/volparossa-mail-update",
  "managed_root": "/home/alex/.local/share/volparossa-managed-mail",
  "core_cli": "/usr/bin/volparossa",
  "control_socket": "/run/volparossa/control/agent.sock",
  "publisher_key": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "min_feed_revision": 1,
  "core_revision": "0123456789abcdef0123456789abcdef01234567",
  "min_sequence": 1
}
```

For the Core system package, the owner must already have operator access
through `volparossa-users`. If this membership was just granted, start a
fresh login session so the user service sees it. An owner-private socket
also works for an owner's own Core instance. The system agent needs a
Core binary and daemon that support `content fetch-name --ephemeral-cache`.

Enable the timer for this user session. On a system installation, the Core
agent owns and removes the cache for each tick. An owner-run Core instance
uses the unit's temporary runtime directory. The trusted metadata and the
latest tick result in `last-attempt.json` remain under `state`.

```sh
systemctl --user daemon-reload
systemctl --user enable --now volparossa-mail-update.timer
systemctl --user list-timers volparossa-mail-update.timer
journalctl --user -u volparossa-mail-update.service
```

Read `last-attempt.json` for the latest timer result and use `--status` for
the current installation's last startup check.
