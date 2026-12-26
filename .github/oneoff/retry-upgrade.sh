#!/bin/bash
# One-off, throwaway branch (never merged). The new code is in place, but its
# database upgrade was cut off or failed: runs it again, in maintenance mode.
# verify.sh comes after it. Yes/no only: these logs are public.
set -euo pipefail
say() { echo "retry-upgrade: $*"; }
stop() { say "$1"; exit 1; }
nc() { kubectl -n apps exec deploy/nextcloud -c nextcloud -- "$@"; }
occ() { nc su -p www-data -s /bin/sh -c "php /var/www/html/occ $*"; }
dir=/var/www/html/data/.pre-upgrade
occ status --output=json 2>/dev/null | jq -e '.maintenance == true and .needsDbUpgrade == true' >/dev/null 2>&1 \
  || stop "no half-done upgrade in maintenance mode here; nothing changed"
log=$dir/retry-$(date -u +%Y%m%dt%H%M%Sz).log
# Under the lock the image takes for its own upgrade: Nextcloud has none against two at once.
rc=0; nc bash -c "umask 077; flock -n -E 75 /var/www/html/nextcloud-init-sync.lock su -p www-data -s /bin/sh -c 'php /var/www/html/occ upgrade -n' > $log 2>&1" >/dev/null 2>&1 || rc=$?
[ "$rc" != 75 ] || stop "an upgrade is still running; nothing changed"
# The updater logs everything while it runs, and puts the level back only if it
# gets to its end: a cut-off one leaves "everything" behind.
level=$(nc sh -c "php -r 'include \$argv[1]; echo \$CONFIG[\"loglevel\"] ?? 2;' \"\$(ls -t $dir/config-*.php | head -n 1)\"" 2>/dev/null) || level=2
occ config:system:set loglevel --value="$level" --type=integer >/dev/null 2>&1 || say "could not put the log level back"
[ "$rc" = 0 ] || stop "it failed again (exit $rc); its output is in the .pre-upgrade folder; maintenance mode stays ON"
occ status --output=json 2>/dev/null | jq -e '.needsDbUpgrade == false and .maintenance == true' >/dev/null 2>&1 \
  || stop "it ended, but an upgrade is still pending; maintenance mode stays ON"
say "database upgrade finished; maintenance mode stays ON until verify.sh"
