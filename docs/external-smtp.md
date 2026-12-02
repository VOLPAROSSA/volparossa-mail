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
3. Use the settings below with the distribution's normal SMTP listener and
   SMTP relay transport. Replace the example domain, local address and
   certificate paths. Use a recipient table containing each actual
   Stalwart mailbox for that domain.

```ini
myhostname = mx.example.org
mydomain = example.org
inet_interfaces = 192.0.2.10
inet_protocols = ipv4
smtp_bind_address = 0.0.0.0
mydestination =
mynetworks = 127.0.0.0/8
recipient_delimiter =
authorized_mailq_users = root
authorized_submit_users =

relay_domains = example.org
relay_recipient_maps = hash:/etc/postfix/volparossa_recipients
relay_transport = relay:[127.0.0.1]:2525
smtpd_relay_before_recipient_restrictions = yes
smtpd_relay_restrictions = reject_unauth_destination
smtpd_recipient_restrictions = reject_non_fqdn_recipient, check_recipient_access hash:/etc/postfix/volparossa_recipients, reject
smtpd_sasl_auth_enable = no

smtpd_tls_security_level = may
smtpd_tls_cert_file = /etc/postfix/tls/mx-chain.pem
smtpd_tls_key_file = /etc/postfix/tls/mx-key.pem
```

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

The current [hosted Thunderbird evidence](https://github.com/VOLPAROSSA/volparossa-mail/actions/runs/46932598211)
covers loopback SMTP and paired Mail. Verify the public gateway and DNS
for each deployment.
