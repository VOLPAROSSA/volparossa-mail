# Mail Debian candidate

The package builder stages the paired Mail payload, the separate shared-Core
setup scripts, a private Thunderbird 161.0 runtime and a private Node 24.19.0
runtime in `/usr/lib/volparossa-mail`. The Debian package depends on the shared
`volparossa` package and `volparossa-core-apps (= 1)`.

The default command prints the package plan.

```sh
python3 -B packaging/mail_debian.py
```

Build mode is restricted to an unprivileged Linux x86_64 process on an approved
GitHub-hosted runner. Supply the paired archive made from the exact checkout,
the original pinned Mozilla and Node archives, and a directory containing the
three original npm archives named in `integration/signal-mail/package-lock.json`.
The builder checks their digests before staging the payload.

```sh
python3 -B packaging/mail_debian.py --build \
  --paired-bundle "$INPUT/volparossa-paired-mail-linux.tar.gz" \
  --thunderbird-archive "$INPUT/thunderbird.tar.xz" \
  --node-archive "$INPUT/node.tar.xz" \
  --npm-archives "$INPUT/npm" \
  --output "$OUTPUT/volparossa-mail_0.1.8-6_amd64.deb" \
  --source-date-epoch "$SOURCE_DATE_EPOCH"
```

The source XPI determines the application version. Debian revision `6` recognizes
the DNS worker packaged inside Core. Revision `5` updated Thunderbird and locked its Gecko inference engine
and experimental extension inference API off in the private runtime. The package
ships the paired extension and its native host. The VOLPAROSSA public AI overlay,
add-on, compute host and models are excluded. The established paired archive retains its
original member inventory. The separate setup scripts are added during outer
Debian packaging.

The builder writes a new output and uses a private temporary directory. Package
assembly has no network operations. It stages the exact lock-authenticated npm
package contents, including upstream licenses, and retains the Node license,
Thunderbird distribution notices, MPL text and source references.

The locked libsignal npm archive omits its license text. The package supplies
the unchanged upstream license from its exact release commit, records its
source in `libsignal-license.json` and verifies that license before staging.

The candidate has no maintainer scripts. Open **VOLPAROSSA Mail** from the
desktop app menu or run `volparossa-mail`. The first launch creates and enrolls
a private profile at `~/.local/share/volparossa-mail/profile`. Later launches
reuse that profile. To select a different owner-private profile explicitly,
pass its directory to the launcher.

```sh
volparossa-mail --profile "$MAIL_PROFILE"
```

Enrollment keeps its owner-private state beside the selected profile, in a
directory named `.volparossa-mail-` followed by a profile-path hash. It binds
that state to the profile's directory identity and provides separate HOME,
configuration, data and cache directories for the application.
The native host registration uses that application HOME and the packaged Node
executable.

The private Thunderbird distribution supplies `distribution/policies.json` with
the paired XPI's installed file URL. Enrollment verifies this package-owned
policy before preparing the profile. The private runtime locks
`toolkit.policies.perUserDir` off so existing profiles also use the distribution
policy under automation. Existing profile preferences and legacy runtime policy
files are preserved. Thunderbird gives an administrator's system policy precedence.
[Pinned policy implementation](https://hg.mozilla.org/releases/mozilla-release/raw-file/b00bde68873aedb80bea5c3ff8eba8344b50d3b4/toolkit/components/enterprisepolicies/EnterprisePoliciesParent.sys.mjs)

To prepare the enrollment separately from application startup, use
`volparossa-mail --profile "$MAIL_PROFILE" --prepare-only`. Its
`state: prepared` result describes the local files and registration. The [package workflow](../.github/workflows/mail-debian-package.yml) opens the installed desktop entry through GIO
on a disposable Debian 13 X11 display with networking isolated.
It checks the visible private Thunderbird process, the active paired extension in
the selected profile, the installed XPI bytes, the packaged native host registration,
and the rendered name and email address fields.

The private runtime operates beside an existing Thunderbird installation.
Use `volparossa-mail --paired core`, `--paired signal`, `--paired contacts`
and `--paired receive` for the packaged equivalents of the source commands.
The [installation guide](../docs/shared-core-linux.md) gives the owner workflow.

The desktop check uses a synthetic owner and a fresh profile. Account setup,
live shared-Core attachment and distribution each require separate evidence.

The Node archive digest comes from the official versioned checksum manifest.
[Node checksums](https://nodejs.org/dist/v24.19.0/SHASUMS256.txt)
The Thunderbird pin and notices are retained in the source checkout.
[Thunderbird provenance](thunderbird-linux-x64.json)
