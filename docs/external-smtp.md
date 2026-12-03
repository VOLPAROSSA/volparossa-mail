# Receive Internet mail at an owner-operated gateway

An owner can run Postfix as the public mail exchanger for a domain and keep
the [Stalwart mailbox](../README.md#run-an-owner-mailbox-as-a-linux-service)
on the same Linux host. The path is public SMTP on TCP 25 to Postfix, then
SMTP on `127.0.0.1:2525` to Stalwart. Thunderbird reads from the owner
mailbox and keeps the outgoing server configured on the existing account.

The owner authorizes Postfix to read ordinary incoming mail. Postfix may
hold the full message in its local queue before Stalwart accepts it. The
owner must protect both services' data, backups, logs and keys. STARTTLS
can protect the Internet hop when the sending server negotiates it, and
the second hop stays on the owner's host. Ciphertext-only paired custody
uses a separate delivery path. [Postfix TLS policy](https://manpages.debian.org/trixie/postfix/postconf.5.en.html#smtpd_tls_security_level)

## Set up the receiver

1. Provision the Stalwart mailbox for the actual address to receive, using
   the linked owner setup. Keep Stalwart SMTP, IMAP and JMAP on loopback.
2. Use a dedicated Debian 13 Postfix instance with an IPv4 address assigned
   to the host. TCP 25 must be reachable through the operator's network and
   provider. Obtain a server certificate for the public MX name. The port
   exposed for this path is TCP 25.
3. Use the [tested gateway settings](../packaging/postfix/owner-gateway.cf)
   in the dedicated instance's `main.cf` with the distribution's normal
   SMTP listener and relay transport. Replace the example domain, local
   address and certificate paths. Use a recipient table containing each
   actual Stalwart mailbox for that domain.

In `/etc/postfix/volparossa_recipients`, list complete addresses. Keep the
table free of wildcard entries and compile it after each change.

```text
owner@example.org OK
```

```sh
sudo postmap hash:/etc/postfix/volparossa_recipients
sudo postfix check
sudo postconf -n
sudo postconf -M smtp/inet relay/unix
sudo postconf -P
```

Check that the public listener has no overrides that grant relay
permission or enable submission. Restart the dedicated instance after a
bind change. The bracketed relay address sends locally with no DNS MX
lookup. The SMTP client lets Linux choose the source address for that hop.
[Postfix relay controls](https://www.postfix.org/SMTPD_ACCESS_README.html) ·
[Recipient table syntax](https://manpages.debian.org/trixie/postfix/access.5.en.html) ·
[Relay transport syntax](https://manpages.debian.org/trixie/postfix/transport.5.en.html) ·
[Postfix listener address](https://manpages.debian.org/trixie/postfix/postconf.5.en.html#inet_interfaces)

## Verify before publishing MX

- From a separate network, connect to the intended listener. Verify
  STARTTLS for the intended MX name. Test that an unknown recipient in
  the owner domain and a recipient in an unrelated domain are both
  refused at `RCPT TO`, before sending either message body.
- Send a synthetic message with a unique Message-ID to a listed address
  and open it in Thunderbird. Check the Message-ID, sender, subject and
  body. Repeat with Thunderbird closed during SMTP delivery.
- In the test deployment, stop Stalwart briefly and send a different
  synthetic message. If Postfix acknowledges that message, verify that
  it stays queued, reaches Stalwart after restart and appears only once
  in the Inbox. A Postfix acknowledgement and an Inbox delivery are
  separate observations.
- Check that the public network reaches only the intended SMTP port and
  cannot reach the local Stalwart listeners. Configure abuse controls
  and review retention on Postfix, which sees the original SMTP sender.

Publish the domain's MX record once those checks pass. Its target must
resolve to the reachable gateway address. Publish address records only
for transports the gateway serves. If the owner host is offline, sending
servers may retry within their own queue lifetimes. Any secondary MX
that accepts ordinary messages becomes an additional trusted receiver.

The [isolated Postfix and Stalwart trial](evidence/README.md#postfix-gateway-and-queue-recovery)
verified STARTTLS for its test MX name, recipient restrictions and
exactly-once delivery of a queued message after mailbox restart. Verify
the public listener, DNS and delivery for each deployment. The follow-up
trial also opened the recovered message in Thunderbird's ordinary Inbox
over IMAPS using the documented owner mailbox setup.
