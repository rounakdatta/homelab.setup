#!/bin/bash
# One-off, throwaway branch (never merged). Pulls the new Nextcloud image, then
# freezes Nextcloud and backs it up before its upgrade. Maintenance mode stays
# ON through the upgrade; if anything here fails, the next step (put-back.sh)
# turns it off again and nothing is upgraded. Yes/no and counts only: these
# logs are public.
set -euo pipefail
M=${RUNNER_TEMP:?}   # marker files: frozen, ready
say() { echo "pre-upgrade: $*"; }
stop() { say "$1"; exit 1; }
nc() { kubectl -n apps exec deploy/nextcloud -c nextcloud -- "$@"; }
nci() { kubectl -n apps exec -i deploy/nextcloud -c nextcloud -- "$@"; }
occ() { nc su -p www-data -s /bin/sh -c "php /var/www/html/occ $*"; }
db_sh() { kubectl -n databases exec deploy/mariadb -c mariadb -- bash -c "$@"; }
copy_sh() { kubectl -n databases exec nextcloud-dump-check -c mariadb -- bash -c "$@"; }

# 0. Healthy, on the version its Deployment runs; the new one is another.
live=$(kubectl -n apps get deploy nextcloud -o jsonpath='{.spec.template.spec.containers[0].image}')
now=$(sed -n 's/^.*nextcloud:\([0-9][0-9.]*\)-apache@.*$/\1/p' <<<"$live")
tag=$(sed -n 's/^  tag: "\(.*\)"$/\1/p' kubernetes/apps/nextcloud/values.yaml)
[ -n "$now" ] && [ -n "$tag" ] || stop "could not read the versions; nothing changed"
[ "${tag%%-*}" != "$now" ] || stop "the cluster already runs the new version; nothing changed"
st=$(occ status --output=json 2>/dev/null) || stop "occ status failed; nothing changed"
jq -e --arg v "$now" '.installed == true and .maintenance == false and .needsDbUpgrade == false and .versionstring == $v' <<<"$st" >/dev/null 2>&1 \
  || stop "nextcloud is not healthy on the version it should run; nothing changed"
[ "$(kubectl -n velero get backupstoragelocation default -o jsonpath='{.status.phase}')" = Available ] \
  || stop "the backup location is not Available; nothing changed"
kubectl -n velero get backups -o json | jq -e '[.items[] | select((.status.phase // "New") | IN("New", "InProgress", "WaitingForPluginOperations", "Finalizing"))] | length == 0' >/dev/null \
  || stop "another backup is running; nothing changed"
db=$(kubectl -n apps get secret nextcloud-credentials -o jsonpath='{.data.db-name}' | base64 -d)
[ -n "$db" ] && [ "$(occ config:system:get dbname 2>/dev/null)" = "$db" ] || stop "the database name does not match config.php; nothing changed"
enabled=$(occ app:list --output=json 2>/dev/null | jq -r '.enabled | keys[]') || stop "could not list the apps; nothing changed"
[ -n "$enabled" ] || stop "no apps listed; nothing changed"
intact=yes; occ integrity:check-core >/dev/null 2>&1 || intact=no
say "healthy, backup location Available, no backup running, $(grep -c . <<<"$enabled") apps enabled; code exactly the release's: $intact"

# 1. The new image, pulled while the site is still up (a pod that runs `true`).
node=$(kubectl -n apps get pods -l app.kubernetes.io/name=nextcloud -o jsonpath='{.items[0].spec.nodeName}')
kubectl -n apps delete pod nextcloud-prepull --ignore-not-found >/dev/null
kubectl apply -f - >/dev/null <<EOF
apiVersion: v1
kind: Pod
metadata: {name: nextcloud-prepull, namespace: apps}
spec:
  nodeName: $node
  restartPolicy: Never
  containers:
    - name: prepull
      image: ${live%%:*}:$tag
      imagePullPolicy: IfNotPresent
      command: ["/bin/true"]
      resources: {requests: {cpu: 10m, memory: 16Mi}, limits: {cpu: 100m, memory: 64Mi}}
EOF
phase=
for _ in $(seq 150); do
  phase=$(kubectl -n apps get pod nextcloud-prepull -o jsonpath='{.status.phase}' 2>/dev/null || true)
  case "$phase" in Succeeded|Failed) break ;; esac
  sleep "${POLL:-10}"
done
kubectl -n apps delete pod nextcloud-prepull --ignore-not-found >/dev/null
[ "$phase" = Succeeded ] || stop "the new image could not be pulled; nothing changed"
say "new image is on the node: yes"

# An empty database server like the live one, to load the dump into later. It
# listens on nothing, sees the dumps read-only and keeps its data in the pod.
kubectl -n databases delete pod nextcloud-dump-check --ignore-not-found >/dev/null
kubectl -n databases get deploy mariadb -o json | jq '.spec.template.spec.containers[0] as $c | {
  apiVersion: "v1", kind: "Pod", metadata: {name: "nextcloud-dump-check", namespace: "databases"},
  spec: {restartPolicy: "Never", terminationGracePeriodSeconds: 5, automountServiceAccountToken: false,
    containers: [{name: "mariadb", image: $c.image, args: ($c.args + ["--skip-networking"]),
      env: [{name: "MARIADB_ALLOW_EMPTY_ROOT_PASSWORD", value: "1"}, {name: "MARIADB_INITDB_SKIP_TZINFO", value: "1"}],
      resources: {requests: {cpu: "500m", memory: "256Mi"}, limits: {cpu: "1", memory: "1Gi"}},
      volumeMounts: [{name: "data", mountPath: "/var/lib/mysql"}, {name: "dumps", mountPath: "/dumps", subPath: "dumps", readOnly: true}]}],
    volumes: [{name: "data", emptyDir: {}}, {name: "dumps", persistentVolumeClaim: {claimName: "mariadb-pvc"}}]}}' | kubectl apply -f - >/dev/null
up=no
for _ in $(seq 60); do
  # Its first start is a private one that ends by itself; process 1 is the
  # server only after that.
  if copy_sh '[ "$(cat /proc/1/comm)" = mariadbd ] && mariadb -uroot -e "SELECT 1"' >/dev/null 2>&1; then up=yes; break; fi
  sleep "${POLL:-5}"
done
[ "$up" = yes ] || stop "the empty database server did not start; nothing changed"
say "empty database server to test the dump in: up"

# With new code and an old database, anyone could start the upgrade from the
# web, also in maintenance mode. The image ships this off; config.php may not.
occ config:system:set upgrade.disable-web --value=true --type=boolean >/dev/null 2>&1 || stop "could not switch the web updater off"

# 2. Freeze writes; let requests and background jobs already running finish.
touch "$M/frozen"
occ maintenance:mode --on >/dev/null 2>&1 || stop "could not turn maintenance mode on"
occ status --output=json 2>/dev/null | jq -e '.maintenance == true' >/dev/null 2>&1 || stop "maintenance mode did not turn on"
say "maintenance mode: on"
sleep "${SETTLE:-60}"
busy=yes
for _ in $(seq 90); do
  n=$(kubectl -n apps exec deploy/nextcloud -c nextcloud-cron -- sh -c 'grep -l "[c]ron.php" /proc/[0-9]*/cmdline 2>/dev/null | wc -l' 2>/dev/null) || n=
  if [ "$n" = 0 ]; then busy=no; break; fi
  sleep "${POLL:-10}"
done
[ "$busy" = no ] || stop "a background job was still running after 15 minutes"
say "no background job running: yes"

# 3. The database, dumped inside its own pod onto its own volume (/dumps, root
#    only): it never leaves the server. One transaction, writes frozen. Named
#    without .part only once it is complete and holds every table.
ts=$(date -u +%Y%m%dt%H%M%Sz)
dump=/dumps/nextcloud-before-upgrade-$ts.sql.gz
db_sh 'set -euo pipefail; umask 077
  mariadb-dump --skip-ssl -uroot -p"$MARIADB_ROOT_PASSWORD" --single-transaction --quick --routines --triggers --events --hex-blob --default-character-set=utf8mb4 --databases "$1" | gzip -6 > "$2.part"' \
  _ "$db" "$dump" >/dev/null 2>&1 || stop "the database dump failed"
sizes=$(db_sh 'set -euo pipefail
  gzip -t "$2.part"
  zcat "$2.part" | tail -n 1 | grep -q "^-- Dump completed"
  have=$(mariadb --skip-ssl -uroot -p"$MARIADB_ROOT_PASSWORD" -N -B -e "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE()" "$1")
  got=$(zcat "$2.part" | grep -c "^CREATE TABLE ")
  [ "$have" -gt 0 ] && [ "$have" = "$got" ]
  mv "$2.part" "$2"
  echo "$got of $have tables, $(stat -c %s "$2") bytes gzipped"' \
  _ "$db" "$dump" 2>/dev/null) || stop "the database dump is incomplete"
say "database dump complete: $sizes"

# Loaded into the empty server, does it hold the same as the live database?
# Every table's checksum, on both sides; nothing writes while this is frozen.
copy_sh 'set -euo pipefail; zcat "$1" | mariadb -uroot' _ "$dump" >/dev/null 2>&1 || stop "the dump does not load into an empty server"
sums='set -euo pipefail
  q() { mariadb --skip-ssl -uroot ${MARIADB_ROOT_PASSWORD:+-p"$MARIADB_ROOT_PASSWORD"} -N -B "$1"; }
  { printf "CHECKSUM TABLE "; echo "SELECT CONCAT(CHAR(96), table_name, CHAR(96)) FROM information_schema.tables WHERE table_schema = DATABASE() ORDER BY table_name" | q "$1" | paste -sd,; } | q "$1"'
a=$(db_sh "$sums" _ "$db" 2>/dev/null) && b=$(copy_sh "$sums" _ "$db" 2>/dev/null) || stop "could not compare the loaded dump with the live database"
kubectl -n databases delete pod nextcloud-dump-check --ignore-not-found --wait=false >/dev/null
[ -n "$a" ] && ! grep -q NULL <<<"$a" || stop "the live database gave no checksums"
[ "$a" = "$b" ] || stop "$(diff <(echo "$a") <(echo "$b") | grep -c '^<') table(s) of the loaded dump differ from the live database"
say "dump loaded into an empty server: all $(grep -c . <<<"$a") tables identical to the live ones"

# 4. config.php, the apps from the app store (an upgrade updates those too), the
#    list of enabled apps and the old image's name, root only, beside the last
#    ones. go-back.sh reads them. `state` says whether it has been
#    open since: frozen, going-back or open.
dir=/var/www/html/data/.pre-upgrade
nc sh -c "umask 077; mkdir -p $dir && cp /var/www/html/config/config.php $dir/config-$ts.php" >/dev/null 2>&1 || stop "could not copy config.php"
nc sh -c "umask 077; tar czf $dir/custom_apps-$ts.tar.gz -C /var/www/html custom_apps && tar tzf $dir/custom_apps-$ts.tar.gz" >/dev/null 2>&1 || stop "could not save the apps from the app store"
nci sh -c "umask 077; cat > $dir/enabled-$ts.txt" <<<"$enabled" >/dev/null 2>&1 || stop "could not save the list of apps"
nci sh -c "umask 077; cat > $dir/image-$ts.txt" <<<"$live" >/dev/null 2>&1 || stop "could not save the image's name"
nci sh -c "umask 077; cat > $dir/intact-$ts.txt" <<<"$intact" >/dev/null 2>&1 || stop "could not save the code check's result"
nci sh -c "umask 077; cat > $dir/state" <<<frozen >/dev/null 2>&1 || stop "could not note that it is frozen"
nc sh -c "chown root:root $dir $dir/* && chmod 700 $dir && chmod 600 $dir/*" >/dev/null 2>&1 || stop "could not lock the saved files"
say "config.php, the app store's apps and the list of apps saved: yes"

# 5. A fresh backup of both pods and their volumes, taken frozen.
name=pre-nextcloud-upgrade-$ts
kubectl apply -f - >/dev/null <<EOF
apiVersion: velero.io/v1
kind: Backup
metadata: {name: $name, namespace: velero}
spec:
  includedNamespaces: [apps, databases]
  orLabelSelectors:
    - matchLabels: {app.kubernetes.io/name: nextcloud}
    - matchLabels: {app: mariadb}
  defaultVolumesToFsBackup: true
  storageLocation: default
  ttl: 2160h
EOF
phase=
for _ in $(seq 240); do
  phase=$(kubectl -n velero get backup "$name" -o jsonpath='{.status.phase}' 2>/dev/null || true)
  case "$phase" in
    Completed) break ;;
    PartiallyFailed|Failed|FailedValidation|Deleting) stop "the backup ended $phase" ;;
  esac
  sleep "${POLL:-15}"
done
[ "$phase" = Completed ] || stop "the backup did not finish within an hour"
errors=$(kubectl -n velero get backup "$name" -o jsonpath='{.status.errors}')
[ "${errors:-0}" = 0 ] || stop "the backup reported errors"
# Exactly the four volumes, each with a real snapshot of a plausible size
# (about half of what last night's backup held).
kubectl -n velero get podvolumebackups -l velero.io/backup-name="$name" -o json | jq -e '
  {"mariadb-data": 200, "nextcloud-data": 10000, "nextcloud-main": 350, "obsidian": 300} as $floor
  | [.items[] | {v: .spec.volume, p: .status.phase, s: (.status.snapshotID // ""), mb: ((.status.progress.totalBytes // 0) / 1048576)}] as $x
  | ($x | map(.v) | sort) == ($floor | keys)
    and all($x[]; .p == "Completed" and .s != "" and .mb > $floor[.v])' >/dev/null 2>&1 \
  || stop "the backup is missing a volume, or one looks too small"
# A backup that finishes after this script gave up looks the same but is newer
# than its dump, so only a good one gets this mark.
kubectl -n velero label backup "$name" nextcloud-freeze=good >/dev/null || stop "could not mark the backup"
say "backup complete: 0 errors; code+config, files, Obsidian notes and the volume with the dump each snapshotted, none too small"

touch "$M/ready"
say "ready for the upgrade; maintenance mode stays ON. Saved as $ts"
