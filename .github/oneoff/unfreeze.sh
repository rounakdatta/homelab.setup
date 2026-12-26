#!/bin/bash
# One-off, throwaway branch (never merged). For when Nextcloud was frozen and the
# upgrade never came: marks it frozen, so put-back.sh, the next step, turns
# maintenance mode off. Refuses once the new version is deployed or on its way,
# and while a go-back is half done: that database may be half loaded.
set -euo pipefail
kubectl -n apps get deployment nextcloud -o json | jq -e '.spec.template.spec.containers[0].image | contains(":33.0.10-")' >/dev/null \
  || { echo "unfreeze: the old version is not what is deployed; nothing changed"; exit 1; }
[ "$(kubectl -n apps exec deploy/nextcloud -c nextcloud-cron -- cat /var/www/html/data/.pre-upgrade/state 2>/dev/null)" != going-back ] \
  || { echo "unfreeze: a go-back was started; run nc-go-back again instead; nothing changed"; exit 1; }
git fetch -q --depth=1 origin main && [ "$(git show FETCH_HEAD:kubernetes/apps/nextcloud/values.yaml | grep -cF '  tag: "33.0.10-')" = 1 ] \
  || { echo "unfreeze: main has the new version; re-run its deploy, or put the old tag back in main first; nothing changed"; exit 1; }
touch "${RUNNER_TEMP:?}/frozen"
