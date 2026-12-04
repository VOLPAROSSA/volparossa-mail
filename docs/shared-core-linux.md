# Install Mail with the shared Core on Debian 13

The Debian 13 amd64 release runs on 64-bit Intel and AMD computers. It contains
Mail, its private Thunderbird and Node runtimes, and the shared Core package
with its embedded DNS worker.
Download the archive and checksum from the public GitHub release. Open a terminal
in the download folder.

[Mail download](https://github.com/VOLPAROSSA/volparossa-mail/releases/latest/download/volparossa-mail-debian13-amd64.tar.gz)
· [SHA-256 checksum](https://github.com/VOLPAROSSA/volparossa-mail/releases/latest/download/volparossa-mail-debian13-amd64.tar.gz.sha256)
· [Release notes](https://github.com/VOLPAROSSA/volparossa-mail/releases/latest)

```sh
sha256sum --check --strict volparossa-mail-debian13-amd64.tar.gz.sha256
tar -xzf volparossa-mail-debian13-amd64.tar.gz
./installer/install --install
```

To preview the transaction, run `./installer/install` without `--install`.
Installation requests administrator authorization. It installs Core when absent,
reuses a compatible Core and refuses an incompatible installation. The same
installer invocation, started from your ordinary account, prepares your Mail
profile and a local Core identity. APT
uses the system's configured Debian sources for ordinary dependencies.
Run `./installer/volparossa-app-install --check-core` for the compatibility
report. If it reports `unmanaged_core_installation`, resolve the existing
manual installation before proceeding. The installer preserves its files.

For an existing Debian Mail installation, close Thunderbird and use the newer
verified archive. Run `./installer/install --upgrade` to preview and
`./installer/install --upgrade --install` to apply the update. The upgrade from
0.1.7-4 to 0.1.8-4 preserved both installed Core packages, the enrolled profile,
preferences, address book and owner identity.
[Upgrade transcript](https://github.com/VOLPAROSSA/volparossa/actions/runs/47206277579/attempts/1)

Open **VOLPAROSSA Mail** from the app menu. Add your email address in Thunderbird's
account form to use your existing mail service. Mail stores its private default
profile in `~/.local/share/volparossa-mail/profile`. Core operator permissions
and network participation are only needed for paired delivery.
[Native first-launch test](https://github.com/VOLPAROSSA/volparossa-mail/actions/runs/47150026737/attempts/1)
· [SMTP and IMAP test of the packaged Thunderbird](https://github.com/VOLPAROSSA/volparossa-mail/actions/runs/47183138969/attempts/1)

The standalone installer starts the participant discovery service for the default desktop
profile. If the desktop session is still unavailable, Mail retries when it first opens.
The service can listen with an empty contact list. Peers on separate internet connections
need a reachable endpoint to make the first connection. The service uses the desktop
owner's encrypted identity and does not activate the system routing roles or change the firewall.

The bundle upgrades an installed Core with the integrated DNS worker when Mail needs
a newer participant capability. If you still use a Core release with a separate DNS worker,
install the new standalone Core package first, then run the Mail upgrade.

## Configure Core for paired delivery

Run the setup command from the account that runs Thunderbird.

```sh
volparossa-mail --paired core status
```

The command checks the installed Core, its DNS worker, the versioned application
contract and the mailbox commands.
It then checks the packaged control socket and asks the running Core for its
status. JSON reports `missing`, `incompatible`, `service_needed`,
`access_needed`, `setup_needed` or `connected`. The separate
`network_connected` field reports whether Core currently has a usable route.
An `access_needed` result requires operator-group access in the current
desktop session. A `service_needed` result requires Core service setup.

Contact pairing uses the local Core configuration prepared by the installer
unless you supply an explicit `--core-config`. To use an existing identity, choose an existing
owner-private directory and explicitly supply your existing encrypted identity
and passphrase file. Both files and their containing directories must be
private to the Thunderbird account.

```sh
volparossa-mail --paired core attach \
  --config "$MAIL_PRIVATE_DIRECTORY/core.json" \
  --identity "$MAIL_PRIVATE_DIRECTORY/identity.key" \
  --passphrase-file "$MAIL_PRIVATE_DIRECTORY/passphrase"
```

Use the resulting `core.json` with the contact pairing command's
`--core-config` option. An identical retry reuses that config. An existing
different config requires choosing a new destination. Identity unlocking and
recipient authorization are checked during the ordinary contact pairing flow.
Core network participation requires a configured network and reachable peers.
The installer prepares the local profile and keys. A working paired delivery
still requires an authenticated recipient and the providers in their signed invitation.
[Core installation and setup](https://github.com/VOLPAROSSA/volparossa/blob/main/packaging/README.md)

After opening the desktop profile once, use the packaged commands for Signal
profile creation, contact management and pickup. They run with the packaged Node
runtime and the same address book as the Thunderbird add-on.

```sh
volparossa-mail --paired signal init --profile "$SIGNAL_PROFILE" --bundle "$PUBLIC_BUNDLE"
volparossa-mail --paired contacts list
```

Use the arguments from [contact pairing](../integration/signal-mail/README.md#send-a-draft-to-its-explicitly-paired-email-address)
with `volparossa-mail --paired contacts pair`. For [owner mailbox pickup](../integration/peer-mail/README.md#pick-up-mail-for-one-paired-contact),
use those arguments with `volparossa-mail --paired receive`, including `--watch`
if you want it to keep checking. For a different Thunderbird profile, put
`--profile "$THUNDERBIRD_PROFILE"` before `--paired`.
