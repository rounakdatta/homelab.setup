#!/bin/bash
# Rehearses the Nextcloud upgrade on a throwaway machine: real k3s, real images,
# the manifests as main and the branch render them, and the one-off scripts as
# they are. Only the backup tool is a stand-in. No secrets, no homelab.
#   rehearse.sh <good|goback|cutoff>
set -uo pipefail
scenario=$1; R=$PWD; O=$R/.github/oneoff; T=$O/rehearsal; W=$(mktemp -d); bad=0
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml RUNNER_TEMP=$W/rt POLL=3 SETTLE=5; mkdir -p "$RUNNER_TEMP"
H='Host: nextcloud.taptappers.club'
at() { date +%T; }
step() { printf '\n=== %s %s\n' "$(at)" "$*"; }
is() { if [ "$2" = "$3" ]; then echo "PASS  $1: $2"; else echo "WRONG $1: got $2, wanted $3"; bad=1; fi; }
run() { local want=$1 what=$2; shift 2; "$@" > "$W/out" 2>&1; local r=$?; sed 's/^/    /' "$W/out"; [ $r = 0 ] || r=1; is "$what, exit" $r "$want"; }
occ() { kubectl -n apps exec deploy/nextcloud -c nextcloud -- su -p www-data -s /bin/sh -c "php /var/www/html/occ $*" 2>/dev/null; }
side() { kubectl -n apps exec deploy/nextcloud -c nextcloud-cron -- "$@" 2>/dev/null; }
ip() { kubectl -n apps get svc nextcloud -o jsonpath='{.spec.clusterIP}'; }
dav() { curl -s -m 60 -u "admin:$PW" -H "$H" -H 'OCS-APIRequest: true' "$@"; }
code() { dav -o /dev/null -w '%{http_code}' "$@"; }
ready() { kubectl -n apps rollout status deployment/nextcloud --timeout="${1:-900s}" >/dev/null 2>&1 && echo yes || echo no; }
version() { occ status --output=json | jq -r '"\(.versionstring) maintenance \(.maintenance) pending \(.needsDbUpgrade)"'; }
# The Service can lag a few seconds behind a pod that is Ready.
answers() { for _ in $(seq 90); do [ "$(code -X PROPFIND -H 'Depth: 0' "http://$(ip)/remote.php/dav/files/admin/")" = 207 ] && return; sleep 1; done; echo "WRONG WebDAV does not answer" >&2; }
# A stranger needs no login, cookie or token for this: the header alone gets past Nextcloud's CSRF check.
stranger() {
  for _ in $(seq 90); do curl -s -m 5 -H "$H" "http://$(ip)/status.php" | grep -q installed && break; sleep 1; done
  curl -s -m 120 -H "$H" -H 'OCS-APIRequest: true' "http://$(ip)/core/ajax/update.php" > "$W/stranger"
  if grep -qi 'command line' "$W/stranger"; then echo refused; else tr '\n' ' ' < "$W/stranger" | cut -c1-300; fi
}
# What people have in it: every file's hash, the public link, the calendar, the notes.
people() {
  local b; b=http://$(ip); answers
  dav -X PROPFIND -H 'Depth: 1' "$b/remote.php/dav/files/admin/kept/" | grep -oE '/kept/[^<]+' | sort -u | while read -r p; do echo "$p $(dav "$b/remote.php/dav/files/admin$p" | sha256sum | cut -c1-16)"; done
  echo "link $(curl -s -m 60 -H "$H" -H 'X-Requested-With: XMLHttpRequest' "$b/public.php/dav/files/$(cat "$W/token")" | sha256sum | cut -c1-16)"
  for p in login "s/$(cat "$W/token")" "index.php/s/$(cat "$W/token")"; do echo "page ${p%/*} $(curl -s -m 60 -o /dev/null -w '%{http_code}' -H "$H" "$b/$p")"; done
  echo "event $(dav "$b/remote.php/dav/calendars/admin/personal/kept.ics" | grep -c 'SUMMARY:kept')"
  echo "note $(dav "$b/remote.php/dav/files/admin/Obsidian/note.md")"
  echo "second user $(occ user:list --output=json | jq -r 'keys | join(",")')"
}

# Why a page fails: the server's own words, and which repair helps.
why() {
  local u; u="http://$(ip)/s/$(cat "$W/token")"; page() { curl -s -m 60 -o /dev/null -w '%{http_code}' -H "$H" "$u"; }
  echo "    share page: $(page)"; [ "$(page)" = 200 ] && return
  side sh -c 'tail -n 400 /var/www/html/data/nextcloud.log' | jq -rc 'select(.level >= 3) | [.time, .app, .message[0:200], (.exception.Exception // ""), ((.exception.File // "") + ":" + ((.exception.Line // 0) | tostring)), ([.exception.Trace[]? | "\(.file // "?"):\(.line // 0)"][0:6] | join(" < ")), (.exception.Previous.Message // "")]' | tail -4 | sed 's/^/    log: /'
  echo "    scan-app-data: $(occ files:scan-app-data | tr '\n' ' ' | cut -c1-200)"; echo "    share page after it: $(page)"
  echo "    repair: $(occ maintenance:repair | grep -ciE 'error|warn') complaints"; echo "    share page after it: $(page)"
}

# The setup itself failed, so nothing after it would mean anything.
giveup() { echo "SOMETHING IS WRONG ($scenario): $1; stopping here"; kubectl get pods -A; kubectl -n "$2" describe "$3" | tail -15; kubectl -n "$2" logs "$3" -c "$4" --tail=50; exit 1; }

step "k3s"
curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION=v1.34.5+k3s1 INSTALL_K3S_EXEC='server --disable traefik --disable metrics-server --write-kubeconfig-mode 644' sh - >/dev/null 2>&1
export REAL_KUBECTL; REAL_KUBECTL=$(command -v kubectl); export PATH=$T/bin:$PATH
for _ in $(seq 60); do kubectl get nodes 2>/dev/null | grep -q ' Ready' && break; sleep 2; done; kubectl get nodes --no-headers | awk '{print $2, $5}'
for _ in $(seq 60); do kubectl get sc local-path >/dev/null 2>&1 && break; sleep 2; done

step "manifests: main, and this branch"
# Left out: what needs Traefik, and the config migration that ran long ago. The
# live server's user is `admin`; the manifests' own is never used there.
only='select(.kind != "IngressRoute" and .kind != "Middleware" and .kind != "Job" and .kind != "Ingress") | (select(.kind == "Secret") | .data."nextcloud-username") = "YWRtaW4="'
kustomize build --enable-helm "$R/kubernetes/apps/nextcloud" 2>/dev/null | yq "$only" > "$W/new.yaml"
OLD=$(git rev-parse origin/main) NEW=$(git rev-parse HEAD); git worktree add -q "$W/main" "$OLD" && kustomize build --enable-helm "$W/main/kubernetes/apps/nextcloud" 2>/dev/null | yq "$only" > "$W/old.yaml"
grep -hoE 'nextcloud:33[0-9.]*-apache' "$W/old.yaml" | sort | uniq -c; grep -hoE 'nextcloud:33[0-9.]*-apache' "$W/new.yaml" | sort | uniq -c

# The scripts ask GitHub what main has. Here that is a folder, and main moves by hand.
git init -q --bare "$W/origin.git"; git remote set-url origin "$W/origin.git"
main_is() { git push -q -f origin "$1:refs/heads/main" 2>/dev/null && echo "    main now has $(git show "$1:kubernetes/apps/nextcloud/values.yaml" | sed -n 's/^  tag: "\([0-9.]*\).*/\1/p')"; }
main_is "$OLD"
# The way back in main: the new branch with nothing but the old tag.
v=kubernetes/apps/nextcloud/values.yaml; git worktree add -q --detach "$W/rev" "$NEW"; sed -i "s|^  tag: \".*\"$|$(grep '^  tag: "' "$W/main/$v")|" "$W/rev/$v"
git -C "$W/rev" -c user.name=t -c user.email=test@example.com commit -qam 'Nextcloud: the old tag again'; REV=$(git -C "$W/rev" rev-parse HEAD)
kustomize build --enable-helm "$W/rev/kubernetes/apps/nextcloud" 2>/dev/null | yq "$only" > "$W/rev.yaml"; is "the way back changes only the tag" "$(git diff --numstat "$NEW" "$REV" | tr '\t' ' ')" "1 1 $v"

step "database and first install, on the old version"
kubectl create ns apps >/dev/null; kubectl create ns databases >/dev/null; RP=$(openssl rand -hex 12); DP=$(openssl rand -hex 12)
kubectl -n databases create secret generic mysql-credentials --from-literal=root-password="$RP" >/dev/null
kubectl -n apps create secret generic nextcloud-credentials --from-literal=db-name=nextcloud --from-literal=db-username=nextcloud --from-literal=db-password="$DP" >/dev/null
kubectl apply -k "$R/kubernetes/databases/mariadb" >/dev/null; kubectl apply -k "$R/kubernetes/databases/mysql" >/dev/null
printf 'apiVersion: v1\nkind: PersistentVolumeClaim\nmetadata: {name: nextcloud-data-pvc, namespace: apps}\nspec: {accessModes: [ReadWriteOnce], storageClassName: local-path, resources: {requests: {storage: 5Gi}}}\n' | kubectl apply -f - >/dev/null
kubectl -n databases rollout status deploy/mariadb --timeout=300s >/dev/null 2>&1 || giveup "the practice database did not start" databases deploy/mariadb mariadb
kubectl -n databases exec deploy/mariadb -c mariadb -- mariadb --skip-ssl -uroot -p"$RP" -e "CREATE DATABASE nextcloud CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci; CREATE USER nextcloud@'%' IDENTIFIED BY '$DP'; GRANT ALL ON nextcloud.* TO nextcloud@'%'"
# The first start installs, so it must not wait for a config.php.
yq '(select(.kind == "Deployment") | .spec.template.spec.initContainers) |= map(select(.name != "wait-for-config"))' "$W/old.yaml" | kubectl -n apps apply -f - >/dev/null
r=$(ready 1200s); is "installed" "$r" yes; [ "$r" = yes ] || giveup "the first install did not finish" apps deploy/nextcloud nextcloud
PW=$(kubectl -n apps get secret nextcloud -o jsonpath='{.data.nextcloud-password}' | base64 -d)
kubectl -n apps apply -f "$W/old.yaml" >/dev/null; sleep 3; is "restarts on the old version" "$(ready)" yes; version
# The live server's config folder came from an older setup: config.php alone.
side sh -c 'cp /var/www/html/config/apps.config.php /tmp/a; rm -f /var/www/html/config/upgrade-disable-web.config.php'

# Background jobs far more often than the real five minutes.
( while sleep 10; do side su -p www-data -s /bin/sh -c 'php -f /var/www/html/cron.php' >/dev/null; done ) & cron=$!; trap 'kill $cron 2>/dev/null' EXIT

step "things people have in it"
b=http://$(ip); answers; dav -X MKCOL "$b/remote.php/dav/files/admin/kept" >/dev/null
for i in $(seq 25); do head -c $((RANDOM * 20)) /dev/urandom > "$W/f"; code -T "$W/f" "$b/remote.php/dav/files/admin/kept/file$i.bin"; echo; done | sort | uniq -c
head -c 60000000 /dev/urandom > "$W/f"; is "a 60 MB file" "$(code -T "$W/f" "$b/remote.php/dav/files/admin/kept/big.bin")" 201
dav -d path=/kept/file1.bin -d shareType=3 "$b/ocs/v2.php/apps/files_sharing/api/v1/shares?format=json" | jq -r .ocs.data.token > "$W/token"
printf 'BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//t//EN\r\nBEGIN:VEVENT\r\nUID:kept\r\nDTSTAMP:20261226T000000Z\r\nDTSTART:20261227T000000Z\r\nSUMMARY:kept\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n' > "$W/e.ics"
is "a calendar event" "$(code -X PUT -H 'Content-Type: text/calendar' --data-binary @"$W/e.ics" "$b/remote.php/dav/calendars/admin/personal/kept.ics")" 201
side sh -c 'echo "a note" > /srv/obsidian/note.md; chown 33:33 /srv/obsidian/note.md'
kubectl -n apps exec deploy/nextcloud -c nextcloud -- su -p www-data -s /bin/sh -c 'OC_PASS=Rehearsal-2026-x php /var/www/html/occ user:add --password-from-env second' >/dev/null 2>&1
[ "$(curl -s -m 60 -o /dev/null -w '%{http_code}' -H "$H" "$b/login")" = 200 ] || { echo "    short links written, as on the live server"; occ maintenance:update:htaccess; }
people > "$W/before"; echo "$(wc -l < "$W/before") facts to compare later"; tail -7 "$W/before"
is "the public link gives the file itself" "$(awk '/^link/{print $2}' "$W/before")" "$(awk '$1 == "/kept/file1.bin"{print $2}' "$W/before")"; is "pages, short links too" "$(awk '/^page/{print $3}' "$W/before" | sort -u | tr '\n' ' ')" "200 "
occ app:list --output=json | jq -r '.enabled | length' | sed 's/^/apps enabled: /'
# An app from the app store with an update waiting: the upgrade takes it along, and going back must bring the old one back.
addon() { occ app:list --output=json | jq -r '.enabled.theming_customcss // "off"'; }
occ app:remove theming_customcss; side bash -c 'set -o pipefail; curl -sfL https://github.com/nextcloud-releases/theming_customcss/releases/download/v1.21.0/theming_customcss-v1.21.0.tar.gz | tar xz -C /var/www/html/custom_apps && chown -R 33:33 /var/www/html/custom_apps/theming_customcss'; occ app:enable theming_customcss
is "an app with an update waiting" "$(addon) $(version | grep -oE 'pending [a-z]+')" "1.21.0 pending false"

freeze() { rm -f "$RUNNER_TEMP"/{frozen,ready}; run 0 "freeze.sh" bash "$O/freeze.sh"; run 0 "put-back.sh after it" bash "$O/put-back.sh"; is "frozen" "$(version | grep -oE 'maintenance [a-z]+')" "maintenance true"; is "an upload while frozen" "$(code -T "$W/e.ics" "$b/remote.php/dav/files/admin/late.txt")" 503; is "the test database server is gone" "$(for _ in $(seq 20); do kubectl -n databases get pod nextcloud-dump-check >/dev/null 2>&1 || { echo yes; break; }; sleep 1; done)" yes; }
upgrade() { kubectl -n apps apply -f "$W/new.yaml" | grep -v unchanged; }
same() { people > "$W/after"; is "everything people had is the same ($1)" "$(diff "$W/before" "$W/after" > "$W/d" && echo yes || echo no)" yes; cat "$W/d"; }

case $scenario in
good)
  step "freeze, back up"; freeze
  step "never upgraded after all: unfreeze"
  rm -f "$RUNNER_TEMP"/{frozen,ready}; run 0 "unfreeze.sh" bash "$O/unfreeze.sh"; run 0 "put-back.sh after it" bash "$O/put-back.sh"; version; same "unfrozen"
  step "freeze again, then upgrade as the merge does"; freeze; main_is "$NEW"; run 1 "unfreeze.sh refuses once main has the new version" bash "$O/unfreeze.sh"; upgrade
  step "a file that is not the release's: stays shut"; is "upgraded pod is up" "$(ready 1800s)" yes; side touch /var/www/html/core/stray.php
  run 1 "verify.sh holds" bash "$O/verify.sh"; is "still frozen" "$(version | grep -oE 'maintenance [a-z]+')" "maintenance true"; side rm /var/www/html/core/stray.php
  step "check and reopen"; run 0 "verify.sh" bash "$O/verify.sh"; version; is "on the new version" "$(version | cut -d' ' -f1)" 33.0.12; is "the app's update" "$(addon)" 1.22.0; same "upgraded"
  is "unfreeze.sh refuses now, exit" "$(bash "$O/unfreeze.sh" >/dev/null 2>&1; echo $?)" 1
  step "an ordinary restart afterwards"; kubectl -n apps delete pod -l app.kubernetes.io/name=nextcloud >/dev/null; sleep 3; is "up again" "$(ready)" yes; same "restarted" ;;
goback)
  state() { side cat /var/www/html/data/.pre-upgrade/state; }
  step "freeze, back up, upgrade"; freeze; main_is "$NEW"; upgrade; sleep 5; is "upgraded pod is up, still frozen" "$(ready 1800s)" yes; version; is "the app's update" "$(addon)" 1.22.0
  step "go back"; run 1 "go-back.sh refuses while main has the new version" bash "$O/go-back.sh"; is "state" "$(state)" frozen; main_is "$REV"
  setsid bash "$O/go-back.sh" > "$W/o" 2>&1 & p=$!; for _ in $(seq 900); do grep -q 'running the old image' "$W/o" && break; sleep 0.2; done; sleep "${CUT_AFTER:-1}"; kill -9 -- "-$p" 2>/dev/null; wait $p 2>/dev/null; sed 's/^/    /' "$W/o"
  is "cut off in the middle of it" "$(grep -c 'old image: yes' "$W/o")$(grep -c 'in place' "$W/o")" 10; is "state" "$(state)" going-back
  run 1 "unfreeze.sh refuses a half-done go-back" bash "$O/unfreeze.sh"
  run 0 "go-back.sh again" bash "$O/go-back.sh"; version; is "state" "$(state)" open; is "on the old version" "$(version | cut -d' ' -f1)" 33.0.10; is "the app" "$(addon)" 1.21.0; same "gone back"; why
  is "going back twice is refused, exit" "$(bash "$O/go-back.sh" > "$W/o" 2>&1; echo $?)" 1; sed 's/^/    /' "$W/o"
  occ maintenance:mode --on >/dev/null; run 1 "frozen again later by something else: go-back.sh refuses" bash "$O/go-back.sh"; occ maintenance:mode --off >/dev/null; same "refused"
  step "main deployed again with the old tag, then the upgrade a second time"; kubectl -n apps apply -f "$W/rev.yaml" | grep -v unchanged; sleep 3; is "old version from main" "$(ready)" yes; version
  freeze; main_is "$NEW"; upgrade; run 0 "verify.sh" bash "$O/verify.sh"; version; same "upgraded the second time" ;;
cutoff)
  step "the trap: the old start-up script in maintenance mode"
  occ maintenance:mode --on >/dev/null; kubectl -n apps delete pod -l app.kubernetes.io/name=nextcloud >/dev/null; sleep 100
  is "old script: the web container keeps failing" "$(kubectl -n apps get pods -l app.kubernetes.io/name=nextcloud -o json | jq '[.items[].status.containerStatuses[] | select(.name == "nextcloud") | .restartCount] | add > 0')" true
  rm -f "$RUNNER_TEMP"/{frozen,ready}; run 0 "unfreeze.sh with it down" bash "$O/unfreeze.sh"; run 0 "put-back.sh after it" bash "$O/put-back.sh"; is "comes back by itself" "$(ready 600s)" yes; same "recovered"
  step "freeze, then cut the upgrade off in the middle"; freeze; main_is "$NEW"; upgrade >/dev/null
  cut=no; for _ in $(seq 1200); do
    if kubectl -n apps exec deploy/nextcloud -c nextcloud -- sh -c 'grep -la "[o]cc upgrade" /proc/[0-9]*/cmdline' 2>/dev/null | grep -q .; then cut=yes; break; fi; sleep 0.3; done
  sleep "${CUT_AFTER:-1}"; sudo k3s crictl stop --timeout 0 "$(sudo k3s crictl ps -q --name '^nextcloud$' | head -1)" >/dev/null; is "cut off while upgrading" $cut yes; sleep 5
  is "a pod comes up on the half-done upgrade" "$(ready 900s)" yes; version
  is "a stranger starting the upgrade from the web is" "$(stranger)" refused; is "still pending after that" "$(version | grep -oE 'pending [a-z]+')" "pending true"
  run 1 "verify.sh holds" bash "$O/verify.sh"; is "still frozen" "$(version | grep -oE 'maintenance [a-z]+')" "maintenance true"
  bash "$O/retry-upgrade.sh" > "$W/first" 2>&1 & p=$!; for _ in $(seq 300); do kubectl -n apps exec deploy/nextcloud -c nextcloud -- sh -c 'grep -la "[o]cc.upgrade" /proc/[0-9]*/cmdline' 2>/dev/null | grep -q . && break; sleep 0.1; done
  run 1 "a second retry beside a running one" bash "$O/retry-upgrade.sh"; wait $p; r=$?; sed 's/^/    /' "$W/first"; is "retry-upgrade.sh, exit" $r 0; run 0 "verify.sh" bash "$O/verify.sh"; version; same "upgraded after a cut-off"
  is "log level put back" "$(occ config:system:get loglevel)" "$(kubectl -n apps exec deploy/nextcloud -c nextcloud -- sh -c "php -r 'include \$argv[1]; echo \$CONFIG[\"loglevel\"] ?? 2;' \"\$(ls -t /var/www/html/data/.pre-upgrade/config-*.php | head -n 1)\"")" ;;
esac
step "result"; [ $bad = 0 ] && echo "ALL PASS ($scenario)" || echo "SOMETHING IS WRONG ($scenario)"
if [ $bad != 0 ]; then kubectl get pods -A; kubectl -n apps logs deploy/nextcloud -c nextcloud --tail=60; kubectl -n apps logs deploy/nextcloud -c nextcloud --previous --tail=40; fi
exit $bad
