# Install VOLPAROSSA public AI for Thunderbird

The Linux archive contains the Thunderbird add-on and its native messaging
host. Use Thunderbird 157.0 or later, Python 3 and a running same-user
`volparossa compute public-serve` service with its public task socket.
[Core public peer service](https://github.com/VOLPAROSSA/volparossa/blob/main/docs/COOPERATIVE_BROWSER.md)

Verify the archive next to its SHA-256 file. For a first installation,
extract it into a new directory that can stay in place while Thunderbird
uses the native host.

```sh
sha256sum --check volparossa-public-ai-linux.tar.gz.sha256
mkdir -p "$HOME/.local/share"
mkdir "$HOME/.local/share/volparossa-mail-public-ai"
tar -xzf volparossa-public-ai-linux.tar.gz -C "$HOME/.local/share/volparossa-mail-public-ai"
cd "$HOME/.local/share/volparossa-mail-public-ai"
python3 -B scripts/public_compute_install.py register --socket /absolute/path/to/core-public.sock
```

In Thunderbird's Add-ons Manager choose **Install Add-on From File** and
select the extracted `volparossa-public-ai.xpi`. Open **VOLPAROSSA AI**
from the toolbar.

The host runs under your account and opens the configured mode-0600
socket in its owner-private directory. The panel requires explicit
confirmation of sharing rights and a supported public license before it
submits your question and text. Use only material fit for public sharing.
Core and participating peers can retain public execution receipts.
