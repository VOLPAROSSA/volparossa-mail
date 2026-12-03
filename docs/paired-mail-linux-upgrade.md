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

Run this in the same shell so the paths are already set.

```sh
test -f "$manifest" && test ! -L "$manifest" &&
  backup=$(mktemp -d "$directory/paired-registration.XXXXXXXX") &&
  mv -T -- "$manifest" "$backup/before.json" &&
  printf 'Saved original registration in %s\n' "$backup" &&
  python3 -B "$new/scripts/peer_draft_install.py" register --node "$node"
```

Keep the printed backup path. If registration fails, use the restore
procedure with that directory.

Open the existing Thunderbird profile and choose **Install Add-on From File**
in Add-ons Manager. Select `$new/volparossa-peer-draft.xpi`. Check that the
installed version matches the release. Reopen a saved draft in the existing
profile and check the displayed recipient and action. For an earlier private
delivery, choose **Check private delivery** on the exact same saved draft.
Start pickup again from the new package using the original profile and journal
paths.

## Restore 0.1.2

If the upgrade fails or you need to return to 0.1.2, close Thunderbird and
stop the paired Mail commands first. Use the same backup directory. If the
new manifest exists, check that it points to the host inside `$new` before
moving it. After a registration failure with no current manifest, restore
the original directly.

```sh
(
  set -eu
  test -f "$backup/before.json"
  if [ -e "$manifest" ] || [ -L "$manifest" ]; then
    mv -T --no-clobber -- "$manifest" "$backup/candidate.json"
    test ! -e "$manifest" && test ! -L "$manifest" || exit 1
  fi
  mv -T --no-clobber -- "$backup/before.json" "$manifest"
  test ! -e "$backup/before.json"
  python3 -m json.tool "$manifest"
)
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
