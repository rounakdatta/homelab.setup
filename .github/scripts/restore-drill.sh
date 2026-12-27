#!/usr/bin/env bash
# Proves that a backup can be restored, which is the only test of one that counts. A throwaway pod
# writes a random word to its disk. That is backed up, deleted, and restored from R2 through the
# same storage location and repository password as every real backup; then the words must agree.
# Touches nothing but the velero-drill namespace, and the backup expires after an hour.
set -euo pipefail
name=drill-$(date -u +%Y%m%d%H%M%S)
word=$(openssl rand -hex 16)
v() { kubectl -n velero "$@"; }
drill() { kubectl -n velero-drill "$@"; }

clean_up() { kubectl delete namespace velero-drill --ignore-not-found --timeout=180s; }
trap 'clean_up || true; v delete restore "$name" --ignore-not-found' EXIT

ended() {  # waits up to 15 minutes for a backup or restore, and says how it ended
  local phase=
  for _ in {1..90}; do
    phase=$(v get "$1" "$name" -o jsonpath='{.status.phase}') || true
    case $phase in Completed | PartiallyFailed | Failed | FailedValidation) break ;; esac
    sleep 10
  done
  echo "$phase"
}

echo "== a pod with a random word on its disk"
clean_up
kubectl create namespace velero-drill
drill apply -f - <<'END'
apiVersion: v1
kind: Pod
metadata: {name: canary}
spec:
  nodeSelector: {node-role.kubernetes.io/control-plane: "true"}
  terminationGracePeriodSeconds: 1
  containers:
    - {name: c, image: busybox:1.36, command: [sleep, "3600"], volumeMounts: [{name: data, mountPath: /data}]}
  volumes:
    - {name: data, emptyDir: {}}
END
drill wait --for=condition=Ready pod/canary --timeout=180s
drill exec canary -- sh -c "echo $word > /data/word"

echo "== back it up"
v create -f - <<END
apiVersion: velero.io/v1
kind: Backup
metadata: {name: $name}
spec: {includedNamespaces: [velero-drill], defaultVolumesToFsBackup: true, storageLocation: default, ttl: 1h0m0s}
END
backup=$(ended backup)
v get podvolumebackups -l velero.io/backup-name="$name" -o custom-columns=VOLUME:.spec.volume,PHASE:.status.phase,BYTES:.status.progress.totalBytes,MESSAGE:.status.message
[ "$backup" = Completed ] || { echo "DRILL FAILED: the backup is '$backup'"; v get backup "$name" -o jsonpath='{.status.failureReason}'; exit 1; }

echo "== delete it, and restore it"
clean_up
v create -f - <<END
apiVersion: velero.io/v1
kind: Restore
metadata: {name: $name}
spec: {backupName: $name}
END
restore=$(ended restore)
v get podvolumerestores -l velero.io/restore-name="$name" -o custom-columns=VOLUME:.spec.volume,PHASE:.status.phase,BYTES:.status.progress.totalBytes,MESSAGE:.status.message
case $restore in
  Completed | PartiallyFailed) ;;
  *) echo "DRILL FAILED: the restore is '$restore'"; v get restore "$name" -o jsonpath='{.status.failureReason}'; exit 1 ;;
esac
drill wait --for=condition=Ready pod/canary --timeout=300s
if [ "$(drill exec canary -- cat /data/word)" = "$word" ]; then
  echo "DRILL PASSED: the restored word is the one written before the backup"
else
  echo "DRILL FAILED: the restored word is another one"
  exit 1
fi
