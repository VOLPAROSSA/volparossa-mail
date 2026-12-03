# Attach Mail to an existing shared Core

The source checkout provides a Debian 13 amd64 setup command for an already
installed shared Core. The first-run components are developed for the outer
application installer. Run the command from the account that runs Thunderbird.

```sh
python3 -B scripts/mail_core_setup.py status
```

The command checks the installed Core and DNS worker packages, their matching
Debian versions, the versioned application contract and the mailbox commands.
It then checks the packaged control socket and asks the running Core for its
status. JSON reports `missing`, `incompatible`, `service_needed`,
`access_needed`, `setup_needed` or `connected`. The separate
`network_connected` field reports whether Core currently has a usable route.
An `access_needed` result requires operator-group access in the current
desktop session. A `service_needed` result requires Core service setup.

To write the Core config consumed by contact pairing, choose an existing
owner-private directory and explicitly supply your existing encrypted identity
and passphrase file. Both files and their containing directories must be
private to the Thunderbird account.

```sh
python3 -B scripts/mail_core_setup.py attach \
  --config "$MAIL_PRIVATE_DIRECTORY/core.json" \
  --identity "$MAIL_PRIVATE_DIRECTORY/identity.key" \
  --passphrase-file "$MAIL_PRIVATE_DIRECTORY/passphrase"
```

Use the resulting `core.json` with the contact pairing command's
`--core-config` option. An identical retry reuses that config. An existing
different config requires choosing a new destination. Identity unlocking and
recipient authorization are checked during the ordinary contact pairing flow.
Automatic Core acquisition and first-time Core initialization remain open.
