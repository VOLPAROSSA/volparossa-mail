# SPDX-License-Identifier: GPL-3.0-only
FROM debian:trixie-20261123-slim@sha256:ab3b3c8c5159eebfca4376430132d53c4d425f869c765ecbe47177a030da575d

RUN printf '#!/bin/sh\nexit 101\n' >/usr/sbin/policy-rc.d \
    && chmod 0755 /usr/sbin/policy-rc.d \
    && printf '%s\n' 'Types: deb' 'URIs: http://snapshot.debian.org/archive/debian/20261123T000000Z/' \
        'Suites: trixie' 'Components: main' 'Check-Valid-Until: no' \
        'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' >/etc/apt/sources.list.d/debian.sources \
    && printf '%s\n' 'postfix postfix/main_mailer_type select No configuration' | debconf-set-selections \
    && apt-get -o Acquire::Retries=3 update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates iproute2 openssl postfix python3 util-linux zlib1g \
        dbus-x11 fonts-dejavu-core libasound2t64 libdbus-glib-1-2 libgtk-3-0t64 \
        libnss3-tools libxtst6 x11-xkb-utils xauth xvfb \
    && useradd --system --user-group --no-create-home --shell /usr/sbin/nologin volparossa-mail \
    && rm -rf /var/lib/apt/lists/*
