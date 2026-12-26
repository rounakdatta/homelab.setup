#!/bin/bash
# Runs after freeze.sh whatever happened to it (failed, timed out, cancelled).
# Frozen but not ready: turn maintenance mode off again. The cron sidecar has
# the same code and config, in case the web container is the one that is down.
set -uo pipefail
M=${RUNNER_TEMP:?}
say() { echo "pre-upgrade: $*"; }
kubectl -n databases delete pod nextcloud-dump-check --ignore-not-found --wait=false >/dev/null 2>&1
[ -e "$M/frozen" ] || { say "nothing was frozen, nothing to put back"; exit 0; }
[ ! -e "$M/ready" ] || { say "frozen and backed up; leaving maintenance mode on for the upgrade"; exit 0; }
for _ in 1 2 3 4 5 6; do
  for c in nextcloud nextcloud-cron; do
    if timeout 60 kubectl -n apps exec deploy/nextcloud -c "$c" -- sh -c 'echo open > /var/www/html/data/.pre-upgrade/state; su -p www-data -s /bin/sh -c "php /var/www/html/occ maintenance:mode --off"' >/dev/null 2>&1; then
      say "stopped before the upgrade: maintenance mode is off again, nothing was upgraded"
      exit 0
    fi
  done
  sleep "${POLL:-10}"
done
say "stopped before the upgrade, and maintenance mode could NOT be turned off"
exit 1
