#!/usr/bin/env bash
# Runs a CronJob now, as its schedule would, and waits for the end (at most 65 minutes).
#   run-cronjob.sh apps/synt-export
# The Job belongs to the CronJob, so its success counts as the CronJob's last one (nightwatch reads
# that). Only the outcome is printed: a job's own log can name what this public log must not, so it
# stays in the cluster (kubectl -n <namespace> logs job/<name>).
set -euo pipefail
namespace=${1%%/*} name=${1#*/}
job=${name:0:40}-manual-$(date +%s)
kubectl -n "$namespace" create job "$job" --from="cronjob/$name"
while [ "$SECONDS" -lt 3900 ]; do
  state=$(kubectl -n "$namespace" get job "$job" -o jsonpath='{.status.conditions[?(@.status=="True")].type}') || true
  case " $state " in
    *' Complete '*) echo "complete after $SECONDS s"; exit ;;
    *' Failed '*) echo "failed after $SECONDS s"; exit 1 ;;
  esac
  sleep 15
done
echo "still running after 65 minutes"
exit 1
