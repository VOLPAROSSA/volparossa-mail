#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-only
set -Eeuo pipefail
stage=preflight
failed_line=unknown
trap 'failed_line=$LINENO' ERR
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && $(id -u) != 0 ]]
[[ $(cat /proc/1/comm) == systemd ]]
python=$1
[[ "$python" == /* && -x "$python" ]]
modules=$(realpath -- "$2")
node=$(realpath -- "$3")
out=$(realpath -- "$4")
account=volparossa-update-trial
owner_home=/home/volparossa-update-trial
[[ ! -e "$owner_home" && ! -L "$owner_home" ]]
if getent passwd "$account" >/dev/null || getent group "$account" >/dev/null; then exit 1; fi
uid=
server=
owner() {
  sudo runuser -u "$account" -- env HOME="$owner_home" XDG_RUNTIME_DIR="/run/user/$uid" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" "$@"
}
cleanup() {
  if [[ -n "$uid" ]]; then
    owner systemctl --user stop volparossa-mail-update.timer volparossa-mail-update.service >/dev/null 2>&1 || true
    sudo loginctl disable-linger "$account"
    sudo loginctl terminate-user "$account" >/dev/null 2>&1 || true
    sudo systemctl stop "user@$uid.service"
    sudo systemctl stop "user-runtime-dir@$uid.service"
  fi
  if [[ -n "$server" ]]; then wait "$server" 2>/dev/null || true; fi
  if getent passwd "$account" >/dev/null; then sudo userdel --remove "$account"; fi
  if getent group "$account" >/dev/null; then sudo groupdel "$account"; fi
}
finish() {
  status=$?
  if [[ "$status" != 0 && -n "$uid" ]]; then
    printf 'Mail timer trial failed stage=%s line=%s\n' "$stage" "$failed_line"
    sudo systemctl show "user@$uid.service" -p ActiveState -p SubState -p Result 2>/dev/null || true
    for socket in /run/user/"$uid"/systemd/private /run/user/"$uid"/bus; do
      if sudo test -S "$socket"; then printf '%s present\n' "${socket##*/}"; else printf '%s absent\n' "${socket##*/}"; fi
    done
    owner systemctl --user show volparossa-mail-update.service \
      -p ActiveState -p Result -p ExecMainStatus 2>/dev/null || true
    owner systemctl --user show volparossa-mail-update.timer \
      -p ActiveState -p SubState -p Result -p LastTriggerUSecMonotonic 2>/dev/null || true
    owner jq -c '{state,reason}' "$owner_home/trial/state/last-attempt.json" 2>/dev/null || true
  fi
  cleanup
  exit "$status"
}
trap finish EXIT
stage=owner_creation
sudo useradd --create-home --user-group --shell /bin/bash "$account"
uid=$(id -u "$account")
base="$owner_home/.local/lib/volparossa-mail-update"
sudo install -d -m 0700 -o "$account" -g "$account" "$base/scripts" "$base/tests/update" \
  "$owner_home/.config/systemd/user/volparossa-mail-update.timer.d"
sudo cp -a -- "$(dirname "$(dirname "$python")")" "$base/python"
sudo cp -- scripts/{mail_update_tick,mail_update,mail_update_feed,mail_managed_install,peer_draft_install,mail_core_socket}.py "$base/scripts/"
sudo cp -- tests/update/{mail_timer_fixture,mail_feed_fixture}.py "$base/tests/update/"
sudo cp -- packaging/systemd/user/volparossa-mail-update.{service,timer} "$owner_home/.config/systemd/user/"
sudo chown -R "$account:$account" "$owner_home"
package="$RUNNER_TEMP/mail-timer-package.tar.gz"
[[ ! -e "$package" && ! -L "$package" ]]
python3 -B scripts/peer_draft_install.py bundle "$package"
sudo install -m 0600 -o "$account" -g "$account" "$package" "$base/package.tar.gz"
sudo cp -a -- "$modules" "$base/node_modules"
sudo chown -R "$account:$account" "$base/node_modules"
fixture="$base/tests/update/mail_timer_fixture.py"
work="$owner_home/trial"
stage=fixture_enrollment
owner "$base/python/bin/python" -I -B "$fixture" prepare "$work" \
  --package "$base/package.tar.gz" --modules "$base/node_modules" --node "$node"
stage=user_manager_start
sudo loginctl enable-linger "$account"
sudo systemctl start "user@$uid.service"
stage=user_bus_wait
for ((attempt=0; attempt<100; attempt++)); do
  if sudo test -S "/run/user/$uid/bus"; then break; fi
  sleep 0.1
done
owner test -S "/run/user/$uid/bus"
stage=unit_verification
printf '[Timer]\nOnCalendar=\nOnActiveSec=1s\nRandomizedDelaySec=0\nAccuracySec=1ms\nPersistent=false\n' |
  owner tee "$owner_home/.config/systemd/user/volparossa-mail-update.timer.d/trial.conf" >/dev/null
owner systemd-analyze --user verify "$owner_home/.config/systemd/user/volparossa-mail-update.service" \
  "$owner_home/.config/systemd/user/volparossa-mail-update.timer"
owner systemctl --user daemon-reload
stage=synthetic_feed_start
owner "$base/python/bin/python" -I -B "$fixture" serve "$work" &
server=$!
for ((attempt=0; attempt<100; attempt++)); do
  if sudo test -f "$work/server-ready"; then break; fi
  sleep 0.1
done
sudo test -f "$work/server-ready"
previous_trigger=0
for phase in deferred selected; do
  stage="timer_${phase}_start"
  owner systemctl --user restart volparossa-mail-update.timer
  stage="timer_${phase}_wait"
  for ((attempt=0; attempt<150; attempt++)); do
    result=$(owner systemctl --user show volparossa-mail-update.service -p ActiveState --value)
    typed_trigger=$(owner busctl --user get-property org.freedesktop.systemd1 \
      /org/freedesktop/systemd1/unit/volparossa_2dmail_2dupdate_2etimer \
      org.freedesktop.systemd1.Timer LastTriggerUSecMonotonic)
    trigger=${typed_trigger#t }
    if [[ "$result" == inactive && "$typed_trigger" == "t $trigger" && "$trigger" =~ ^[0-9]+$ && "$trigger" -gt "$previous_trigger" ]] &&
       owner "$base/python/bin/python" -I -B "$fixture" verify "$work" --package "$base/package.tar.gz" \
         --phase "$phase" > "$out/timer-selected.json.tmp" 2>/dev/null; then break; fi
    sleep 0.2
  done
  [[ "$attempt" -lt 150 ]]
  stage="timer_${phase}_verification"
  [[ $(owner systemctl --user show volparossa-mail-update.service -p TriggeredBy --value) == volparossa-mail-update.timer ]]
  [[ $(owner systemctl --user show volparossa-mail-update.service -p Result --value) == success ]]
  [[ $(owner systemctl --user show volparossa-mail-update.service -p ExecMainStatus --value) == 0 ]]
  [[ $(owner systemctl --user show volparossa-mail-update.service -p RestrictAddressFamilies --value) == AF_UNIX ]]
  owner systemctl --user stop volparossa-mail-update.timer
  previous_trigger=$trigger
done
stage=feed_shutdown
wait "$server"
server=
owner test ! -e "/run/user/$uid/volparossa-mail-update"
stage=cleanup
cleanup
trap - EXIT
stage=cleanup_verification
[[ ! -e "$owner_home" && ! -e "/run/user/$uid" ]]
if getent passwd "$account" >/dev/null; then exit 1; fi
jq '. + {actual_user_timer:true, private_runtime_retired:true, disposable_owner_removed:true,
  unix_only_service:true}' "$out/timer-selected.json.tmp" > "$out/mail-timer.json"
rm -- "$out/timer-selected.json.tmp" "$package"
