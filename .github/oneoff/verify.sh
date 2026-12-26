#!/bin/bash
# One-off, throwaway branch (never merged). After the merge: waits for the
# upgraded Nextcloud pod, checks it, then turns maintenance mode off. Anything
# wrong before that leaves it ON. Yes/no and counts only: these logs are public.
set -euo pipefail
say() { echo "post-upgrade: $*"; }
hold() { say "$1; leaving maintenance mode ON"; exit 1; }
nc() { kubectl -n apps exec deploy/nextcloud -c nextcloud -- "$@"; }
occ() { nc su -p www-data -s /bin/sh -c "php /var/www/html/occ $*"; }

f=kubernetes/apps/nextcloud/values.yaml
want=$(sed -n 's/^  tag: "\([0-9][0-9.]*\)-apache@.*/\1/p' $f)
digest=$(sed -n 's/^  tag: ".*@\(sha256:[0-9a-f]*\)"$/\1/p' $f)
[ -n "$want" ] && [ -n "$digest" ] || hold "could not read the pinned version"

# 1. The new pod, told apart by its image: until the deploy replaces it, the old
#    one is Ready too. Not `rollout status`: it gives up after 10 minutes, and
#    the startup probe allows an upgrade 30.
rolled_out() {
  kubectl -n apps get deployment nextcloud -o json | jq -e --arg d "$digest" '
    (.spec.template.spec.containers[0].image | endswith($d)) and .metadata.generation == .status.observedGeneration
    and .status.replicas == 1 and .status.updatedReplicas == 1 and .status.readyReplicas == 1' >/dev/null 2>&1
}
up=no
for _ in $(seq 160); do if rolled_out; then up=yes; break; fi; sleep "${POLL:-15}"; done
[ "$up" = yes ] || hold "the upgraded pod is not Ready after 40 minutes"
restarts=$(kubectl -n apps get pods -l app.kubernetes.io/name=nextcloud -o json | jq '[.items[].status.containerStatuses[]?.restartCount] | add // 0') || restarts='?'
say "upgraded pod Ready: yes; container restarts: $restarts"

# 2. Code and database are on the new version, and no app was switched off.
st=$(occ status --output=json 2>/dev/null) || hold "occ status failed"
jq -e --arg v "$want" '.installed == true and .versionstring == $v' <<<"$st" >/dev/null 2>&1 || hold "not on the pinned version"
# The image copies its new code first and upgrades the database once: cut off in
# between, it never tries again by itself.
jq -e '.needsDbUpgrade == false' <<<"$st" >/dev/null 2>&1 || hold "the database upgrade was cut off or failed: run retry-upgrade.sh, then this again"
say "on the pinned version, no pending database upgrade: yes"
before=$(nc sh -c 'cat "$(ls -t /var/www/html/data/.pre-upgrade/enabled-*.txt | head -n 1)"' 2>/dev/null) || hold "could not read the saved list of apps"
after=$(occ app:list --output=json 2>/dev/null | jq -r '.enabled | keys[]') || hold "could not list the apps"
[ -n "$before" ] && [ -n "$after" ] || hold "a list of apps is empty"
gone=$(comm -23 <(sort <<<"$before") <(sort <<<"$after") | grep -c . || true)
[ "$gone" = 0 ] || hold "$gone app(s) no longer enabled"
say "apps still enabled: all $(grep -c . <<<"$before")"
# Old files left between the new ones would show here. A "no" from before the
# upgrade is not its doing.
occ integrity:check-core >/dev/null 2>&1 || [ "$(nc sh -c 'cat "$(ls -t /var/www/html/data/.pre-upgrade/intact-*.txt | head -n 1)"' 2>/dev/null)" = no ] \
  || hold "the code is not exactly the release's"
say "code is exactly the release's: yes"

# 3. Serve again. From here on, going back would lose what people write.
nc sh -c 'echo open > /var/www/html/data/.pre-upgrade/state' >/dev/null 2>&1 || hold "could not note that it opens"
occ maintenance:mode --off >/dev/null 2>&1 || hold "could not turn maintenance mode off"
occ status --output=json 2>/dev/null | jq -e '.maintenance == false' >/dev/null 2>&1 || { say "maintenance mode was turned off, but it does not show as off"; exit 1; }
back=$(date +%s)
say "maintenance mode: off, Nextcloud is serving again"

# 4. Worth knowing, not worth holding the site down for.
bad=0
check() { local what=$1; shift; if "$@" >/dev/null 2>&1; then say "$what: yes"; else say "$what: NO"; bad=1; fi; }
links() { nc grep -q front_controller_active /var/www/html/.htaccess; }
schema() { occ db:add-missing-indices && occ db:add-missing-columns && occ db:add-missing-primary-keys; }
# The pod skipped it in maintenance mode; the next ordinary restart will not.
startup() { nc su -p www-data -s /bin/sh -c /docker-entrypoint-hooks.d/before-starting/helm.sh; }
notes() {
  local id; id=$(occ files_external:list --output=json 2>/dev/null | jq -r '.[] | select(.mount_point == "/Obsidian") | .mount_id')
  [ -n "$id" ] && occ files_external:verify "$id" --output=json 2>/dev/null | jq -e '.code == 0'
}
viewer() { grep -qx htmlviewer <<<"$after"; }
jobs_ran() {
  local t; for _ in $(seq 80); do
    t=$(occ config:app:get core lastcron 2>/dev/null || echo 0); [ "${t:-0}" -gt "$back" ] && return 0; sleep "${POLL:-15}"
  done; return 1
}
check "short links are set up" links
check "missing indexes and columns added" schema
check "startup script passes on the new version" startup
check "Obsidian folder is mounted and readable" notes
check "HTML viewer is on" viewer
check "background jobs ran since" jobs_ran
errs=$(nc php -r '$n = 0; $f = @fopen("/var/www/html/data/nextcloud.log", "r");
  if ($f) { $s = fstat($f)["size"]; if ($s > 4000000) { fseek($f, -4000000, SEEK_END); fgets($f); }
    while (($l = fgets($f)) !== false) { $e = json_decode($l, true); if ($e && ($e["level"] ?? 0) >= 3 && strtotime($e["time"] ?? "") >= (int)$argv[1]) $n++; } }
  echo $n;' "$back" 2>/dev/null || echo '?')
say "errors logged since it came back: $errs"
exit $bad
