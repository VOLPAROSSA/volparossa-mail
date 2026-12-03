#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-only
# Installs the shipped unit temporarily on an ephemeral GitHub VM. Both server
# lifetimes and the bootstrap have only private loopback interfaces.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && $(id -u) != 0 ]]
[[ $(cat /proc/1/comm) == systemd ]]
binary=$(realpath -- "$1")
expected=$2
out=$(realpath -- "$3")
package=${4-}
[[ ${#expected} == 64 && $(sha256sum "$binary" | cut -d ' ' -f 1) == "$expected" ]]
lib=/usr/local/libexec/volparossa-mail
state=/var/lib/volparossa-mail
fixture=/run/volparossa-owner-mail-trial
unit=/run/systemd/system/volparossa-mail.service
drop_in=$unit.d
vendor=/usr/lib/systemd/system/volparossa-mail.service
account=volparossa-mail
if [[ -n "$package" ]]; then
  package=$(realpath -- "$package")
  lib=/usr/lib/volparossa-mail-owner
  fixture=/run/volparossa-owner-mail-package-trial
  [[ $(dpkg-deb -f "$package" Package) == volparossa-mail-owner ]]
  if dpkg-query -W volparossa-mail-owner >/dev/null 2>&1; then exit 1; fi
fi
for path in "$lib" "$state" "$fixture" "$unit" "$drop_in" /etc/systemd/system/volparossa-mail.service "$vendor" "$vendor.d"; do
  [[ ! -e "$path" && ! -L "$path" ]]
done
if getent passwd "$account" >/dev/null || getent group "$account" >/dev/null; then exit 1; fi
fixture_before=$(mktemp "$RUNNER_TEMP/owner-service-before.XXXXXX")
fixture_after=$(mktemp "$RUNNER_TEMP/owner-service-after.XXXXXX")
host_namespace=$(readlink /proc/self/ns/net)
cleanup() {
  if [[ -f "$unit" || -f "$vendor" ]] || systemctl is-active --quiet volparossa-mail.service; then
    sudo systemctl stop volparossa-mail.service
  fi
  if [[ -n "$package" ]] && dpkg-query -W volparossa-mail-owner >/dev/null 2>&1; then
    sudo dpkg --purge volparossa-mail-owner
  fi
  sudo rm -rf -- "$fixture" "$unit" "$drop_in" "$state" "$lib"
  sudo systemctl daemon-reload
  if getent passwd "$account" >/dev/null; then sudo userdel "$account"; fi
  if getent group "$account" >/dev/null; then sudo groupdel "$account"; fi
}
trap 'cleanup; rm -f -- "$fixture_before" "$fixture_after"' EXIT
sudo install -d -m 0755 "$fixture/scripts" "$fixture/tests" "$drop_in"
if [[ -n "$package" ]]; then
  sudo dpkg --unpack "$package"
  [[ $(sha256sum "$lib/stalwart" | cut -d ' ' -f 1) == "$expected" && ! -e "$state" ]]
  [[ $(systemctl is-enabled volparossa-mail.service || :) == disabled ]]
  if systemctl is-active --quiet volparossa-mail.service; then exit 1; fi
  verify_unit=$vendor
else
  sudo systemd-sysusers "$PWD/packaging/systemd/volparossa-mail.conf"
  sudo install -d -m 0755 "$lib"
  sudo install -d -m 0700 -o "$account" -g "$account" "$state"
  sudo install -m 0755 "$binary" "$lib/stalwart"
  sudo install -m 0644 packaging/systemd/{store.json,initialize-owner.py} "$lib/"
  sudo install -m 0644 packaging/systemd/volparossa-mail.service "$unit"
  sudo install -m 0644 packaging/systemd/local-jmap.conf "$drop_in/"
  verify_unit=$unit
fi
sudo install -m 0644 scripts/{smoke_stalwart,stalwart_owner_smtp}.py "$fixture/scripts/"
sudo install -m 0644 tests/{owner_service_guest,owner_imaps}.py "$fixture/tests/"
printf '[Service]\nPrivateNetwork=yes\nEnvironment=STALWART_HOSTNAME=mail.volparossa.test\n' |
  sudo tee "$drop_in/disposable.conf" >/dev/null
sudo systemctl daemon-reload
if [[ -n "$package" ]]; then
  /usr/bin/volparossa-mail-owner --help >/dev/null
  [[ $(systemctl show volparossa-mail -p FragmentPath --value) == "$vendor" ]]
fi
sudo systemd-analyze verify "$verify_unit"
sudo systemctl start volparossa-mail
[[ $(systemctl show volparossa-mail -p ConditionResult --value) == no ]]
[[ $(systemctl show volparossa-mail -p MainPID --value) == 0 ]]
guest=/usr/bin/python3
probe="$fixture/tests/owner_service_guest.py"
if [[ -n "$package" ]]; then
  sudo /var/lib/dpkg/info/volparossa-mail-owner.postinst configure
  sudo "$guest" -B "$probe" package-bootstrap "$host_namespace"
else
  sudo systemd-run --quiet --pipe --wait --collect --property=PrivateNetwork=yes \
    --property=User="$account" --property=Group="$account" --property=WorkingDirectory="$state" \
    "$guest" -B "$probe" bootstrap "$host_namespace"
fi
sudo systemctl start volparossa-mail
first=$(systemctl show volparossa-mail -p MainPID --value)
[[ "$first" =~ ^[1-9][0-9]*$ ]]
read_as_owner() {
  sudo nsenter --target "$1" --net -- runuser -u "$account" -- "$guest" -B "$probe" "$2" "$host_namespace"
}
read_as_owner "$first" deliver > "$fixture_before"
sudo systemctl kill --kill-who=main --signal=KILL volparossa-mail
for ((attempt=0; attempt<100; attempt++)); do
  second=$(systemctl show volparossa-mail -p MainPID --value)
  if [[ "$second" =~ ^[1-9][0-9]*$ && "$second" != "$first" ]]; then break; fi
  sleep 0.2
done
[[ "$second" =~ ^[1-9][0-9]*$ && "$second" != "$first" ]]
read_as_owner "$second" read > "$fixture_after"
cmp "$fixture_before" "$fixture_after"
restarts=$(systemctl show volparossa-mail -p NRestarts --value)
[[ "$restarts" == 1 && $(systemctl is-active volparossa-mail) == active ]]
if [[ -n "$package" ]]; then
  sudo systemctl enable volparossa-mail.service
  [[ $(systemctl is-enabled volparossa-mail.service) == enabled ]]
  [[ $(dpkg-query -W -f='${Status}' volparossa-mail-owner) == 'install ok unpacked' ]]
  # dpkg skips prerm for an unpacked package. The Debian install is tested separately.
  sudo /var/lib/dpkg/info/volparossa-mail-owner.prerm remove
  [[ $(systemctl is-enabled volparossa-mail.service || :) == disabled ]]
  if sudo kill -0 "$second" 2>/dev/null; then exit 1; fi
  sudo dpkg --purge volparossa-mail-owner
  [[ $(sudo stat -c %i "$state/store.sqlite") == "$(jq -r .database_inode "$fixture_after")" ]]
  [[ ! -e "$vendor" && ! -e "$lib" && ! -e /usr/bin/volparossa-mail-owner ]]
  sudo systemctl daemon-reload
else
  sudo systemctl stop volparossa-mail
fi
[[ $(systemctl show volparossa-mail -p MainPID --value) == 0 ]]
cleanup
trap 'rm -f -- "$fixture_before" "$fixture_after"' EXIT
[[ ! -e "$state" && ! -e "$lib" && ! -e "$unit" && ! -e "$fixture" ]]
if getent passwd "$account" >/dev/null; then exit 1; fi
jq --arg sha "$expected" --argjson restarts "$restarts" \
  --arg package "$package" \
  '{server_sha256:$sha, missing_store_skipped:true, first_owner_provisioned:true, existing_store_preserved:true, automatic_restarts:$restarts,
    same_mail_and_sqlite:true, private_loopback:true, clean_stop:true, removed:true,
    original_bytes,original_sha256,received_bytes,received_sha256}
    + if $package == "" then {} else {package_dormant_on_unpack:true, package_remove_hook_stopped_service:true,
        package_purge_preserved_mailbox:true, imap_tls_same_message, untrusted_imap_certificate_rejected} end' \
  "$fixture_after" > "$out/owner-service.json"

if [[ -z "$package" ]]; then
  python3 -B tests/owner_imaps.py --server "$binary" > "$out/owner-imaps.json"
  jq -e --arg sha "$expected" '.server_sha256 == $sha and .original_message_read_after_restart and .private_state_removed' "$out/owner-imaps.json"
fi
