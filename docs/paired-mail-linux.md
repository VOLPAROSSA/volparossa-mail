# Install VOLPAROSSA paired mail on Linux

This development package adds a Thunderbird toolbar action for sending a saved
draft to an explicitly paired recipient. It uses the owner's existing
Thunderbird account and address. Ordinary Thunderbird mail remains available.
The recipient can collect private mail into a Stalwart Inbox.

Use the native Linux x86-64 build of Thunderbird 157.0, Python 3, and Node.js
24.19.0 with npm. Private delivery requires a configured VOLPAROSSA Core client,
two authorized mailbox providers, and a paired correspondent. For pickup into
an Inbox, the receiving owner also needs a running Stalwart mailbox.

Verify the archive against the checksum from the same build. Choose a directory
owned by your Linux account and keep it at the same path after setup.

```sh
sha256sum --check volparossa-paired-mail-linux.tar.gz.sha256
mkdir volparossa-paired-mail
tar -xzf volparossa-paired-mail-linux.tar.gz -C volparossa-paired-mail
cd volparossa-paired-mail
npm ci --prefix integration/signal-mail --ignore-scripts --no-audit --no-fund
echo 'e24a9e4c701686327d602944de2fc383bccf1b93c371661dd5998f97d8aed7d4  integration/signal-mail/node_modules/@signalapp/libsignal-client/prebuilds/linux-x64/@signalapp+libsignal-client.node' | sha256sum --check
python3 -B scripts/peer_draft_install.py register --node "$(command -v node)"
```

In Thunderbird's Add-ons Manager, choose **Install Add-on From File** and
select the extracted `volparossa-peer-draft.xpi`. Each owner must verify the
other owner's Signal bundle and Core identity before pairing the address.
Run the contact and pickup commands from this package's directory.

- [Pair an address and configure delivery](https://github.com/VOLPAROSSA/volparossa-mail/blob/main/integration/signal-mail/README.md#send-a-draft-to-its-explicitly-paired-email-address)
- [Set up a Stalwart owner mailbox](https://github.com/VOLPAROSSA/volparossa-mail#run-an-owner-mailbox-as-a-linux-service)
- [Collect mail for a paired contact](https://github.com/VOLPAROSSA/volparossa-mail/blob/main/integration/peer-mail/README.md#pick-up-mail-for-one-paired-contact)

Save a draft in **Local Folders → Drafts**. Select the draft, click **Send draft
to paired contact** and review the addresses before choosing **Send privately**.
The 0.1.2 add-on checks the pairing when you choose **Send privately**. From
0.1.3, the local host checks the pairing during review and enables the action
for a matching draft. Use the add-on and host from the same archive.

From 0.1.5, you can open the same review while writing. Choose
**Review privately** in the compose toolbar. On first use, choose
**Allow compose access** in the review and confirm Thunderbird's prompt.
With the compose window still open, save the message
in **Local Folders → Drafts** and choose the action again. The review uses
the version saved by Thunderbird. Save any newer edits before reopening
the review.

From 0.1.8, turn on **Prefer paired delivery when I press Send** in the review
to use it as the first choice for a message to one paired recipient. A current
draft in **Local Folders → Drafts** opens for review. If the draft contains
unsaved edits, save it locally and press **Send** again. The review asks you to
confirm private custody. Ordinary mail to an unpaired recipient still uses
the Thunderbird account. For a paired recipient, **Allow ordinary send once**
lets you return to that composer and press **Send** again within one minute.
An unconfirmed private delivery can be checked from the same draft.

The sender confirms custody from two providers. The recipient checks for new
mail and opens the delivery in the ordinary Thunderbird Inbox. For an
unconfirmed result, reopen the same draft and choose **Check private delivery**
in 0.1.3 or **Send privately** in 0.1.2. For ordinary mail, choose Thunderbird's
ordinary send action yourself.

The package requires separately obtained Thunderbird, Node, Core and Stalwart
installations. Public SMTP reception, automatic address discovery and
decentralized updates are outside this development package.

The [native owner Inbox workflow](https://github.com/VOLPAROSSA/volparossa-mail/actions/workflows/native-owner-inbox.yml)
keeps the tested package and checksum in an artifact named
`paired-mail-linux-<source-commit>`.
