#!/usr/bin/env bash
# Are the backups healthy? Reads only.
set -uo pipefail
v() { kubectl -n velero "$@"; }

echo "== server and node agents"
v get deployment/velero daemonset/node-agent

echo "== repository password"
password=$(v get secret velero-repo-credentials -o jsonpath='{.data.repository-password}' | base64 -d)
case $password in
  '') echo "MISSING" ;;
  static-passw0rd) echo "Velero's public default: NOT safe" ;;
  *) echo "our own, ${#password} characters" ;;
esac

echo "== where backups go"
v get backupstoragelocations -o custom-columns=NAME:.metadata.name,PHASE:.status.phase,DEFAULT:.spec.default,PREFIX:.spec.objectStorage.prefix,VALIDATED:.status.lastValidationTime

# A new bucket or prefix makes Velero set every repository up again there: then its status is
# recent. An old one that says Ready may be stale.
echo "== repositories"
v get backuprepositories -o json | jq -r '.items[] | [.spec.volumeNamespace, .spec.repositoryType, .status.phase, "status written " + ([.metadata.managedFields[].time] | max), .status.message // empty] | @tsv'

echo "== last backups"
v get backups --sort-by=.metadata.creationTimestamp -o custom-columns=NAME:.metadata.name,PHASE:.status.phase,ERRORS:.status.errors,WARNINGS:.status.warnings,STARTED:.status.startTimestamp | tail -n 7
