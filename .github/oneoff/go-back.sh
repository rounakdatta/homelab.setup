#!/bin/bash
# One-off, throwaway branch (never merged). Puts Nextcloud back as freeze.sh saved
# it: old image, old database, old code, apps and config.php. Nobody's files are
# touched. Only while maintenance mode has been on ever since: whatever was
# written after the dump would be lost. Put the old tag back in main first (that
# line alone, merged with [skip ci]), or a deploy upgrades it again. Yes/no and
# counts only: public logs.
set -euo pipefail
say() { echo "go-back: $*"; }
stop() { say "$1"; exit 1; }
hold() { stop "$1; maintenance mode stays ON; running nc-go-back again is safe"; }
db_sh() { kubectl -n databases exec deploy/mariadb -c mariadb -- bash -c "$@"; }
# The sidecar runs whatever the web container does, on the same volumes.
pod() { kubectl -n apps get pods -l app.kubernetes.io/name=nextcloud -o json | jq -r '[.items[] | select(.metadata.deletionTimestamp == null)] | sort_by(.metadata.creationTimestamp) | last | .metadata.name // ""'; }
side() { kubectl -n apps exec "$(pod)" -c nextcloud-cron -- "$@"; }
web() { kubectl -n apps exec "$(pod)" -c nextcloud -- su -p www-data -s /bin/sh -c "php /var/www/html/occ $*"; }
dir=/var/www/html/data/.pre-upgrade

# 1. Still frozen, never open since, and everything saved is there and whole.
side true >/dev/null 2>&1 || stop "the sidecar cannot be reached; nothing changed"
[ "$(side php -r 'include "/var/www/html/config/config.php"; echo empty($CONFIG["maintenance"]) ? "off" : "on";' 2>/dev/null)" = on ] \
  || stop "maintenance mode is not on, so going back would lose what was written since; nothing changed"
case "$(side cat "$dir/state" 2>/dev/null)" in frozen|going-back) ;; *) stop "it has been open since that backup, so going back would lose what was written since; nothing changed" ;; esac
ts=$(side sh -c "ls -t $dir/image-*.txt | head -n 1" 2>/dev/null | sed -n 's/^.*image-\([0-9tz]*\)\.txt$/\1/p') || ts=
[ -n "$ts" ] || stop "nothing saved to go back to; nothing changed"
old=$(side cat "$dir/image-$ts.txt" 2>/dev/null) || old=
[[ $old =~ ^docker\.io/library/nextcloud:[0-9.]+-apache@sha256:[0-9a-f]{64}$ ]] || stop "the old image's name is not readable; nothing changed"
side sh -c "php -l $dir/config-$ts.php && [ -s $dir/enabled-$ts.txt ] && tar tzf $dir/custom_apps-$ts.tar.gz" >/dev/null 2>&1 || stop "the saved config.php, apps or list of apps is not usable; nothing changed"
dump=/dumps/nextcloud-before-upgrade-$ts.sql.gz
db_sh 'gzip -t "$1" && zcat "$1" | tail -n 1 | grep -q "^-- Dump completed"' _ "$dump" >/dev/null 2>&1 || stop "the saved dump is not whole; nothing changed"
version=${old#*:}; version=${version%%-*}; digest=${old#*@}
git fetch -q --depth=1 origin main && [ "$(git show FETCH_HEAD:kubernetes/apps/nextcloud/values.yaml | grep -cF "\"${old#*:}\"")" = 1 ] || stop "put the old tag back in main first; nothing changed"
side sh -c "echo going-back > $dir/state" >/dev/null 2>&1 || stop "could not note that this started; nothing changed"
say "still frozen; image, config.php, apps and database dump of $ts are all there; main has the old tag"

# 2. The old image. Its web container refuses to start on the newer code; the
#    sidecar runs, and that is what the next steps use.
kubectl -n apps set image deployment/nextcloud nextcloud="$old" nextcloud-cron="$old" >/dev/null || stop "could not set the old image"
on_old=no
for _ in $(seq 120); do
  if kubectl -n apps get pod "$(pod)" -o json 2>/dev/null | jq -e --arg d "$digest" '
      (.spec.containers[0].image | endswith($d)) and any(.status.containerStatuses[]?; .name == "nextcloud-cron" and .state.running != null)' >/dev/null 2>&1; then on_old=yes; break; fi
  sleep "${POLL:-5}"
done
[ "$on_old" = yes ] || hold "the pod with the old image did not come up"
say "running the old image: yes"

# 3. The old database, over the new one. One load at a time: one whose run was cut
#    off goes on by itself in the pod.
db_sh 'set -euo pipefail; umask 077; exec 9> /dumps/go-back.lock; flock -w 900 9; zcat "$1" | mariadb --skip-ssl -uroot -p"$MARIADB_ROOT_PASSWORD" 2> "/dumps/go-back-$2.err"' _ "$dump" "$ts" >/dev/null 2>&1 \
  || hold "the dump did not load; the reason is beside it"
say "old database loaded: yes"

# 4. The old config.php, code and app store's apps; version.php last, as the image does it.
#    The exclude list is what keeps --delete off everybody's files, so no list,
#    no copy.
side bash -c 'set -euo pipefail
  for d in config data custom_apps themes; do grep -qx "/$d/" /upgrade.exclude; done
  cat "$1/config-$2.php" > /var/www/html/config/config.php
  exec 9> /var/www/html/nextcloud-init-sync.lock; flock -w 120 9
  rsync -rlDog --chown www-data:www-data --delete --exclude-from=/upgrade.exclude /usr/src/nextcloud/ /var/www/html/
  t=$(mktemp -d); tar xzf "$1/custom_apps-$2.tar.gz" -C "$t"; [ -d "$t/custom_apps" ]; rsync -a --delete "$t/custom_apps/" /var/www/html/custom_apps/; rm -rf "$t"
  rsync -rlDog --chown www-data:www-data --include /version.php --exclude "/*" /usr/src/nextcloud/ /var/www/html/' _ "$dir" "$ts" >/dev/null 2>&1 \
  || hold "the old code could not be put back"
say "old code, apps and config.php in place: yes"

# 5. Start it.
kubectl -n apps delete pod "$(pod)" --wait=true >/dev/null || hold "could not restart the pod"
up=no
for _ in $(seq 120); do
  if kubectl -n apps get deployment nextcloud -o json | jq -e --arg d "$digest" '
      (.spec.template.spec.containers[0].image | endswith($d)) and .metadata.generation == .status.observedGeneration
      and .status.replicas == 1 and .status.updatedReplicas == 1 and .status.readyReplicas == 1' >/dev/null 2>&1; then up=yes; break; fi
  sleep "${POLL:-10}"
done
[ "$up" = yes ] || hold "the old version is not Ready after 20 minutes"
web status --output=json 2>/dev/null | jq -e --arg v "$version" '.installed == true and .versionstring == $v and .needsDbUpgrade == false' >/dev/null 2>&1 || hold "it is up, but not healthy on the old version"
# The copy brought the image's plain .htaccess; the short links (/s/..., /f/...) are written into it.
web maintenance:update:htaccess >/dev/null 2>&1 || hold "could not write the short-link rules back"
web integrity:check-core >/dev/null 2>&1 || [ "$(side cat "$dir/intact-$ts.txt" 2>/dev/null)" = no ] || hold "the code is not exactly the old version's"
gone=$(comm -23 <(side cat "$dir/enabled-$ts.txt" | sort) <(web app:list --output=json 2>/dev/null | jq -r '.enabled | keys[]' | sort) | grep -c . || true)
[ "$gone" = 0 ] || hold "$gone app(s) are no longer enabled"
say "healthy on the old version, its code intact, every app enabled"

# 6. Serve again.
side sh -c "echo open > $dir/state" >/dev/null 2>&1 || hold "could not note that it opens"
web maintenance:mode --off >/dev/null 2>&1 || stop "all is back, but maintenance mode could not be turned off: run nc-unfreeze"
say "maintenance mode: off, Nextcloud is serving again"

# 7. The upgrade emptied Nextcloud's cache of combined scripts, and the old
#    database still lists those files: public links fail until it is scanned
#    again. An app's command, so only out of maintenance mode. Previews are left
#    out: many, and nothing touched them.
rescan() {
  local d r=1
  for d in js $(side sh -c 'cd /var/www/html/data/appdata_*/ && ls' 2>/dev/null | grep -vxE 'js|preview'); do
    if web files:scan-app-data "$d" >/dev/null 2>&1; then [ "$d" != js ] || r=0; fi
  done
  return $r
}
rescan || stop "public links may fail: run 'occ files:scan-app-data js' by hand"
say "Nextcloud's own cached files scanned again: yes"
