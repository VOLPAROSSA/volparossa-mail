# Mail Debian candidate

The package builder stages the paired Mail payload, the separate shared-Core
setup scripts, a private Thunderbird 157.0 runtime and a private Node 24.19.0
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
  --output "$OUTPUT/volparossa-mail_0.1.7-1_amd64.deb" \
  --source-date-epoch "$SOURCE_DATE_EPOCH"
```

The source XPI determines the application version. Debian revision `1`
identifies this candidate layout. The established paired archive retains its
original member inventory. The separate setup scripts are added during outer
Debian packaging.

The builder writes a new output and uses a private temporary directory. Package
assembly has no network operations. It stages the exact lock-authenticated npm
package contents, including upstream licenses, and retains the Node license,
Thunderbird distribution notices, MPL text and source references.

The locked libsignal npm archive omits its license text. The package supplies
the unchanged upstream license from its exact release commit, records its
source in `libsignal-license.json` and verifies that license before staging.

The candidate has no maintainer scripts. Application first launch uses an
explicitly selected existing owner-private profile directory.

```sh
volparossa-mail --profile "$MAIL_PROFILE"
```

The private runtime operates beside an existing Thunderbird installation.
Shared-Core setup is available at
`/usr/lib/volparossa-mail/app/scripts/mail_core_setup.py`.
Native registration can select the packaged Node executable at
`/usr/lib/volparossa-mail/runtime/node/bin/node`.

This candidate still requires verified first-launch registration and account
setup, an authorized Core distribution and installation flow, integrated
Debian runtime testing and a separate release decision.

The Node archive digest comes from the official versioned checksum manifest.
[Node checksums](https://nodejs.org/dist/v24.19.0/SHASUMS256.txt)
The Thunderbird pin and notices are retained in the source checkout.
[Thunderbird provenance](../third_party/thunderbird-extension-smoke.json)
