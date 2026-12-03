![VOLPAROSSA Mail banner with a fox and sealed envelope in a vintage postage-stamp design](docs/assets/banner-volparossa-mail.png)

# VOLPAROSSA Mail

**Keep your email address. Work toward more control over how mail arrives and stays.**

Changing mail infrastructure should not require abandoning the accounts and
contacts you already use. VOLPAROSSA Mail builds on Thunderbird, aiming to keep
ordinary email alongside encrypted delivery between compatible participants and
an owner-controlled mailbox using Stalwart.

For Debian 13 amd64, download [VOLPAROSSA Mail 0.1.8-5](https://github.com/VOLPAROSSA/volparossa-mail/releases/tag/v0.1.8-5)
and follow the [installation and upgrade guide](docs/shared-core-linux.md).
The installer installs the shared Core or reuses a compatible installation.
Open **VOLPAROSSA Mail** from your app menu and configure your existing email
account in Thunderbird. This release ships without VOLPAROSSA AI features.

On Linux, a Thunderbird user can save a draft locally, review its paired
recipient and send it into encrypted peer custody. The receiving owner’s
Stalwart mailbox checks the complete message before acknowledging both providers.
The owner can pick up messages once, or leave the receiver running to collect
new mail after reconnection. Thunderbird opens them in its ordinary Inbox.
[Download the separate Linux add-on](https://github.com/VOLPAROSSA/volparossa-mail/releases/tag/v0.1.2-alpha.1) ·
[Install the paired-mail add-on](docs/paired-mail-linux.md) ·
[Upgrade an existing paired Mail installation](docs/paired-mail-linux-upgrade.md) ·
[Configure the receiver](integration/peer-mail/README.md) ·
[Read the Thunderbird delivery results](docs/evidence/README.md)

Paired delivery and owner-operated mail hosting require separate setup.

## Keep your mail, add the network

The intended client preserves existing accounts and ordinary mail. Compatible peers
should exchange messages through VOLPAROSSA using the actual Signal Protocol, with
encrypted store-and-forward delivery when a recipient is offline. Stored by peers,
imported by a recipient and read by a user are distinct states. Missing acknowledgements
must not silently trigger ordinary-mail retransmission or hide a delivery failure.

The [paired-owner mail adapter](integration/signal-mail/README.md) uses libsignal
0.100.0 to exchange complete RFC 5322 messages between two explicitly paired
devices. Separate local profiles preserve the original encrypted packet and
message bytes across process restarts.

Paired delivery requires the owners to pair their devices and approve the
recipient’s address. In the protected trial, two independent Core custodians
held the encrypted message while the recipient was offline, and changing
which owner was online preserved the complete message. Automatic address
discovery remains in development. An owner who operates a public SMTP gateway
can follow the separate gateway setup.
[Protected Mail trial](https://github.com/VOLPAROSSA/volparossa/actions/runs/47179643313/attempts/1)
· [Owner-operated SMTP gateway](docs/external-smtp.md)

## Development experiment

The experimental Linux MailExtension opens **VOLPAROSSA AI** from the Thunderbird
toolbar. It uses the public-task panel and protocol also used by the Thunderbird
source overlay. The [Linux installation guide](docs/public-ai-linux.md) covers the
separate development package. The published paired-mail alpha provides delivery
and pickup.

### Start the Core service

Use the same Linux account that runs Thunderbird. You need an active Core client,
an owner-controlled publisher identity and passphrase file, and the provisioned
`smollm2-360m-v1` runtime and model directories. The two directories must be
owner-private. Set the variables below to your existing Core control socket,
absolute runtime, model, identity and passphrase-file paths, and the matching
publisher public key.
[Model and runtime requirements](https://github.com/VOLPAROSSA/volparossa/blob/main/docs/services/DECENTRALIZED_AGENTS.md#initial-executable-backend-development-candidate)

```sh
ai_runtime="${XDG_RUNTIME_DIR:?}/volparossa-mail-ai"
ai_state="${XDG_STATE_HOME:-$HOME/.local/state}/volparossa/public-ai"
mkdir -p -m 0700 -- "$ai_runtime" "$ai_state"
volparossa --control-socket "${CORE_CONTROL_SOCKET:?}" compute public-serve \
  --socket "$ai_runtime/public.sock" --state-parent "$ai_state" \
  --runtime-root "${CORE_AI_RUNTIME_ROOT:?}" --model-root "${CORE_AI_MODEL_ROOT:?}" \
  --identity "${CORE_AI_IDENTITY:?}" --passphrase-file "${CORE_AI_PASSPHRASE_FILE:?}" \
  --publisher-key "${CORE_AI_PUBLISHER_KEY:?}" --model-profile smollm2-360m-v1 \
  --discover-peers --refine-incomplete --refinement-levels 4 \
  --max-seconds 600 --max-task-seconds 2400 --threads 2 --execute
```

Keep the service running while using the panel. Core requires absolute paths
without symlinks for the socket and state directories, owned by the account
with mode 0700.
Discovery enrolls compatible peers for each task. The operator can instead
supply two to four distinct, compatible `--provider-key` values in place of
`--discover-peers`. [Public peer selection](https://github.com/VOLPAROSSA/volparossa/blob/main/docs/COOPERATIVE_BROWSER.md)

### Connect Thunderbird

Use `${XDG_RUNTIME_DIR}/volparossa-mail-ai/public.sock` as the socket path when
following the package guide. From a source checkout, package and register the
extension in another terminal:

```sh
python3 -B scripts/public_compute_install.py package volparossa-public-ai.xpi
python3 -B scripts/public_compute_install.py register \
  --socket "${XDG_RUNTIME_DIR:?}/volparossa-mail-ai/public.sock"
```

In Thunderbird's Add-ons Manager choose **Install Add-on From File**, select
`volparossa-public-ai.xpi`, then open **VOLPAROSSA AI** from the toolbar.
The add-on requests native messaging for the registered host. The host checks a
mode-0600 public service socket in a same-owner mode-0700 directory. Keep the
checkout and configured socket path stable while using the add-on.

It accepts explicitly reviewed **public** text only: the user must confirm sharing,
rights and a supported license before dispatch. It does not harvest mail or attachments,
send private correspondence to compute peers, train on mailbox contents or fall back to
a cloud service. The present public compute endpoint does not provide confidential peer
inference.

The [native package test](docs/evidence/README.md#ai-installation-beside-paired-mail)
installed the extracted Linux bundle beside the published paired Mail alpha.
It verified consent, answer display and cancellation with a synthetic broker.
After AI removal, the same profile still opened the paired draft review. The
[protected live peer trial](docs/evidence/README.md#ai-with-live-core-peers)
used the same add-on and native host bytes. Thunderbird displayed an answer
from two real peers and cancelled a separate live task. Core verified the
protected flows across two route contexts and confirmed cleanup.
Thunderbird Assist and the evaluation of ThunderAI are separate from this integration.

## Own your mailbox

The requested self-hosting extension uses **Stalwart Community** as a separate background
mail service. Closing Thunderbird must not shut down that service. The first integration
work connects an owner-controlled instance. On Linux, an owner can provision a new
local mailbox and run it as a system service independently of the mail client.

The intended service supports both ordinary Internet mail and preferred VOLPAROSSA
delivery. Arbitrary peers must not receive readable mail. Owner-controlled or deliberately
trusted SMTP reception is separate from ciphertext-only custody by peers. Stalwart's
mailbox-body encryption does not by itself protect reception, queued copies or metadata
from the receiving operator. Peer custody must encrypt the complete private message,
including sensitive headers, before sharing it; that cannot retroactively hide ordinary
SMTP plaintext from its receiver. Private offline Internet reception therefore requires
a separately implemented and verified receiving boundary. No confidential-hardware or
always-available delivery claim is made.

### Run an owner mailbox as a Linux service

The supplied systemd unit runs Stalwart Community independently of Thunderbird.
It opens a v0.16.24 SQLite mailbox. Stalwart reads the account, listeners and
certificates configured in that store. Review the listeners before starting it
and use unprivileged ports. The service runs under a dedicated account and
restarts after an unexpected exit.

#### Install the Debian 13 amd64 owner mailbox

The optional owner mailbox uses the same Core installation as the Mail client.
A fresh installation leaves the service disabled. Get the
`owner-mailbox-debian-*` artifact via the authenticated development channel.
Verify the archive against `SHA256SUMS`, then run the shared installer and
initialize the mailbox. [Owner mailbox package workflow](https://github.com/VOLPAROSSA/volparossa-mail/actions/workflows/mail-owner-package.yml)

```sh
sha256sum --check --ignore-missing SHA256SUMS
tar -xzf volparossa-mail-owner-debian13-amd64.tar.gz
./installer/install
./installer/install --install
sudo volparossa-mail-owner init owner@example.test
sudo systemctl enable --now volparossa-mail.service
```

Choose your own lowercase mailbox address and enter the password twice at the
hidden prompt. To add IMAP over TLS at setup, follow the certificate instructions
below and append both options to `volparossa-mail-owner init`. The package creates
the service account so you can put the files in a private directory it can
access, such as one under `/etc/volparossa-mail/`. The setup service isolates home
and temporary directories.
The installed service runs as `volparossa-mail` and uses
`/var/lib/volparossa-mail/store.sqlite`. Removing the package stops its service
and preserves the mailbox there. Back up the store before migrating a manual
installation, then select the packaged unit before starting the restored mailbox.

#### Install from a source checkout

Install the unit and a verified Community executable on the owner's system.
Keep the original server stopped during a migration.

```sh
sudo systemd-sysusers packaging/systemd/volparossa-mail.conf
sudo install -d -m 0700 -o volparossa-mail -g volparossa-mail /var/lib/volparossa-mail
sudo install -D -m 0755 "$STALWART_BINARY" /usr/local/libexec/volparossa-mail/stalwart
sudo install -m 0644 packaging/systemd/store.json packaging/systemd/initialize-owner.py /usr/local/libexec/volparossa-mail/
sudo install -m 0644 packaging/systemd/volparossa-mail.service /etc/systemd/system/
sudo systemctl daemon-reload
```

For a new local mailbox, use your chosen address and enter its password at the
hidden prompt. The temporary setup process requires a private network namespace
because Stalwart's recovery listener binds all interfaces. The initializer opens
the new mailbox with the owner's credentials in normal mode, verifies the Inbox
and publishes the finished SQLite database atomically. Repeating the command
preserves an existing mailbox.

```sh
sudo install -D -m 0644 packaging/systemd/local-jmap.conf /etc/systemd/system/volparossa-mail.service.d/local-jmap.conf
sudo systemctl daemon-reload
sudo systemd-run --quiet --pty --wait --collect -p PrivateNetwork=yes \
  -p User=volparossa-mail -p Group=volparossa-mail -p UMask=0077 -p LimitCORE=0 \
  /usr/bin/python3 -B /usr/local/libexec/volparossa-mail/initialize-owner.py owner@example.test
```

To read this new mailbox in Thunderbird's normal Inbox, add both
`--imap-cert /absolute/path/owner-chain.pem` and
`--imap-key /absolute/path/owner-key.pem` to the initialization command.
Use a PEM server certificate containing the IP Subject Alternative Name
`127.0.0.1`, followed by any needed intermediate certificates. The
matching unencrypted PEM key must be readable only by the service account.
The initializer opens an authenticated TLS connection and selects the owner's
Inbox before publishing the store. The certificate and key are held in the
owner's private Stalwart store across service restarts.

In Thunderbird, choose IMAP at `127.0.0.1`, port `2993`, **SSL/TLS**,
**Normal password**, the full mailbox address and the owner's password. Use a
certificate chain trusted by that Thunderbird profile. For a private CA,
import its independently authenticated CA certificate into the intended profile.
The optional owner account receives IMAP read commands. The default setup
continues to provide the JMAP and SMTP listeners described below.

The local drop-in makes JMAP discovery advertise the same address as the local
listener. The new mailbox accepts JMAP on `http://127.0.0.1:8080` and inbound SMTP on
`127.0.0.1:2525`. The Mail host extension can connect with the full address and
the password you chose. For a migration, use Stalwart's backup and restore
procedure to prepare a consistent store at `/var/lib/volparossa-mail/store.sqlite`
with its associated files owned by `volparossa-mail`. Copying an active SQLite
file can lose uncheckpointed mail. Start the installed service after setup or
restoration.

```sh
sudo systemctl enable --now volparossa-mail.service
systemctl status volparossa-mail.service
```

The unit skips startup if the store is missing or empty. Use
`sudo systemctl disable --now volparossa-mail.service` to stop automatic startup
and leave the mailbox in place. External SMTP reception additionally needs a
trusted receiving host, domain routing, suitable TLS and a reachable endpoint.
See [Receive Internet mail at an owner-operated gateway](docs/external-smtp.md)
for the separate public listener, recipient allowlist and delivery checks.
The isolated [Postfix gateway trial](docs/evidence/README.md#postfix-gateway-and-queue-recovery)
verified STARTTLS and queued delivery into the reopened Stalwart mailbox.

### First connector: choose, connect, import

The [Mail host extension](extensions/volparossa-mail-host/manifest.json) provides an explicit
JMAP connection to your own Stalwart instance. With a user/app password held only in the
tab's memory, you choose an account and mailbox, then optionally import one selected `.eml`
file. It confirms that the stored message ID, destination mailbox and byte count match the import. If the
server returned a message ID but the readback failed, choose **Check stored metadata again**
in the same mailbox. The connector requests that message's metadata once. Disconnecting
clears the pending ID. An import with no confirmed ID requires inspecting the mailbox. This is
not a raw-message integrity proof or confirmation of delivery through VOLPAROSSA.

Nothing connects automatically. Remote origins require HTTPS and explicit host permission;
plain HTTP is restricted to literal loopback addresses. Use a remote operator only if you
deliberately trust it with the account's mail—not a randomly selected storage peer. The
extension does not send mail, collect existing Thunderbird account credentials, administer
Stalwart or start an SMTP service. An uncertain import is not silently retried.

For development, load the extension's `manifest.json` as a temporary Thunderbird add-on.
In **Thunderbird 157.0**, the toolbar action, host permission prompt and native file
picker were exercised against a real **Stalwart Community v0.16.24** mailbox. After the
import, a loopback observer verified Stalwart's successful metadata response and returned
HTTP 503 to Thunderbird. Clicking **Check stored metadata again** confirmed the same
message. The connector issued one upload, one import and two metadata reads. An independent
download from Stalwart matched all 313 selected MIME bytes.
[Thunderbird and Stalwart proof](third_party/thunderbird-stalwart-extension-smoke.json).

The connector now uploads the file chosen in Thunderbird directly. In a browser trial
at the 8 MiB limit, this removed one 8 MiB JavaScript copy while the server received
identical bytes. The mailbox and message requests also omit the unused folder role,
parent and Internet Message-ID. Thunderbird 157.0 repeated the import, explicit
metadata retry and Stalwart crash recovery with the updated connector.
[Native trial inputs and receipts](third_party/thunderbird-selected-file-smoke.json).

A separate native UI test used a controlled JMAP server and a 165-byte message.
[Controlled JMAP proof](third_party/thunderbird-extension-smoke.json).

### Verified: a real mailbox round trip

The pinned **Stalwart v0.16.24 Community** executable was built from unchanged source
with Rust 1.98.1, locked dependencies, SQLite and no Enterprise/default features. Its
development build then passed a disposable, loopback-only test on 30 September 2026:

- Provision a synthetic domain, restricted owner account and mailbox through Stalwart's
  current JMAP management API—not the outdated `/api` examples.
- Run the actual extension adapter with real network requests: discover the account,
  list its mailboxes, upload a selected message, import it and read its metadata back.
- Independently download the stored message and compare all **313 original MIME bytes**.
- Stop the processes, remove the temporary database, passwords, message and raw logs,
  and confirm that the host's route/DNS snapshot is unchanged.

The extension itself still promises metadata verification only; full-byte comparison was
an additional fixture check. The test uses recovery mode inside fresh user, network and
process namespaces. Its `[::]:8080` listener cannot reach the host or Internet, and the
upstream default web-interface download has no external network access. New mount targets
live under disposable `/opt/work`; synthetic addresses use `.test`, which the pinned
server accepts as a reserved domain. No real mail account or public SMTP service is used.

After a separate adapter import, the fixture removed the selected message file,
killed Stalwart and confirmed that its listening socket had closed. A new
Stalwart process reopened the original SQLite database. The server refused an
incorrect password with HTTP 401. The original owner could open the same account
and mailbox and retrieve the exact 313 MIME bytes by the original message ID.
This used a disposable Community server in recovery mode. Add
`--crash-recovery` to the smoke command below to repeat it.
[Mailbox recovery receipt](third_party/stalwart-mailbox-crash-recovery/result.json)
· [Cleanup and host checks](third_party/stalwart-mailbox-crash-recovery/boundary.json).

The September run used the connector adapter directly. The November Thunderbird run
above exercised the same JMAP operations through the interface. A separate local
SMTP trial received mail after Thunderbird quit. The later owner-service trial
exercised process recovery, and the paired receiver verified a peer delivery in
the Inbox after a lost import reply. Public Internet reception remains open.
[September adapter proof](third_party/stalwart-extension-smoke.json) ·
[Owner service and paired delivery](https://github.com/VOLPAROSSA/volparossa-mail/actions/runs/44547309790)

## Source development

The [shared Core setup command](docs/shared-core-linux.md) checks an installed
Debian Core and prepares the private connection config used by contact pairing.

Thunderbird is pinned to **157.0**, commit
`c747bb0160f873ab78692b2450612b232d38c30e`; its paired Gecko revision is recorded in
[`patches/thunderbird-source.json`](patches/thunderbird-source.json).

```sh
# Explicit source-only download; creates a fresh overlay, not a complete browser build.
python3 -B scripts/prepare_source.py --download --output build/thunderbird-overlay

# Requires an existing Node executable, optionally selected by VOLPAROSSA_TEST_NODE.
python3 -B tests/test_integration.py

# Explicit, separate Stalwart source preparation; no server is started.
python3 -B scripts/prepare_stalwart.py --fetch --output build/stalwart-0.16.24
python3 -B scripts/prepare_stalwart.py --validate build/stalwart-0.16.24

# Offline connector protocol and UI contracts; use an existing Node executable.
node --test extensions/volparossa-mail-host/tests/*_contract.mjs
```

The upstream source revision, input hashes and unchanged MPL notice are checked before
patching. Original integration code is GPL-3.0-only; upstream licenses remain unchanged.
See [third-party provenance](THIRD_PARTY_LICENSES.md).

Stalwart Community is separately pinned to **v0.16.24**,
`af37a234981722493b74623a983581691d2b70b6`, with its original licenses and complete source
inventory retained. Preparation requires a fresh output directory and an explicit source
download or already verified archive. The source-preparation manifest records that earlier
stage; the proof receipt above records the later passing development build and live test.
Public-domain deployment and the full account lifecycle remain unfinished. Run recovery tests
in a disposable VM or isolated namespace because the upstream recovery listener binds
to all interfaces by default. See the
[source preparation boundary](third_party/stalwart/NOTICE.md).

`scripts/smoke_stalwart.py` requires explicit paths and independently verified SHA-256
hashes for an existing Stalwart executable and Node runtime, plus a fresh directory under
`build/`. By default it validates inputs and prints the intended changes; `--execute`
runs the isolated test. It downloads or installs nothing. Run its offline fixture checks
with `python3 -B tests/test_stalwart_smoke.py`.

### Reproduce the Thunderbird mailbox recovery trial

Use a nonroot Linux x86_64 account with Python 3.12+, bubblewrap with user namespaces,
D-Bus, X11 client libraries including XTest, and xwininfo. Supply the official en-US
Thunderbird 157.0 archive, a verified Community SQLite Stalwart build and a verified Xvfb
executable. The pinned Mozilla SHA-512 and launcher SHA-256 are recorded in the
[release receipt](third_party/thunderbird-extension-smoke.json).

```sh
mkdir -p build
python3 -B scripts/smoke_thunderbird_stalwart.py \
  --thunderbird-archive "$THUNDERBIRD_ARCHIVE" \
  --stalwart "$STALWART_BINARY" --stalwart-sha256 "$STALWART_SHA256" \
  --xvfb "$XVFB_BINARY" --xvfb-sha256 "$XVFB_SHA256" \
  --output build/thunderbird-recovery --execute
```

Use absolute input paths and hashes obtained from the reviewed builds. Omit `--execute`
to validate the inputs and print the exact revisions. Each execution needs a fresh output
directory. The runner starts a private X display, a new Thunderbird profile and a Stalwart
server with only loopback available. It clicks the extension toolbar action, selects a
synthetic MIME file, interrupts the first metadata response and clicks the retry button.
It then quits Thunderbird and reads the saved mail from the running server. After an
isolated Stalwart process crash, it reopens the same SQLite file, checks that a wrong
password receives HTTP 401 and reads the original account, metadata and message bytes.
The three JSON receipts record the verified inputs, observed sequence and cleanup.

Add `--smtp` to the Thunderbird command above and choose a fresh output directory
to exercise ordinary owner reception. The test configures Stalwart's normal mode
on private loopback ports 2525 and 8080. After Thunderbird quits, a synthetic SMTP
sender submits 267 MIME bytes to the local owner. Stalwart accepts the message
with 250 and refuses both an unknown local recipient and an external relay
recipient with 550. The owner reads the message in the Inbox, then recovers
the same stored bytes, including the receiver's added headers, after Stalwart
restarts. The disposable namespace has no external route.
[SMTP and mailbox receipt](third_party/thunderbird-stalwart-owner-smtp/ui-restart.json)
· [Executable inputs](third_party/thunderbird-stalwart-owner-smtp/inputs.json)
· [Cleanup](third_party/thunderbird-stalwart-owner-smtp/boundary.json).

Use `--inbox` with a fresh output directory to open the delivered message in
Thunderbird’s ordinary IMAP inbox. The trial also needs `openssl` and the NSS
`certutil` command. It runs the SMTP and restart steps, then starts Thunderbird
with a fresh profile, a synthetic owner account and the fixture’s local certificate
authority. It selects the delivered subject in the message list and checks the
rendered body. The IMAP listener uses implicit TLS on loopback port 2993.
[Native inbox result](third_party/thunderbird-stalwart-native-inbox/ui-restart.json) ·
[Verified inputs](third_party/thunderbird-stalwart-native-inbox/inputs.json) ·
[Cleanup](third_party/thunderbird-stalwart-native-inbox/boundary.json)

The **Native Thunderbird owner inbox** workflow rebuilds the pinned Stalwart Community
server and repeats this trial when its inputs change. To run it manually, select the
workflow in Actions and choose **Run workflow**. The artifact contains the build,
mailbox and cleanup receipts. [Workflow](.github/workflows/native-owner-inbox.yml)

The verified Thunderbird 157.0 run recovered all 313 bytes after both lifecycle
checks. [UI and mailbox result](third_party/thunderbird-stalwart-mailbox-crash-recovery/ui-restart.json)
· [Runtime and source hashes](third_party/thunderbird-stalwart-mailbox-crash-recovery/inputs.json)
· [Cleanup and host network](third_party/thunderbird-stalwart-mailbox-crash-recovery/boundary.json)
