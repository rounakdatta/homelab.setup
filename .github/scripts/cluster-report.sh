#!/usr/bin/env bash
# How is the cluster? Its nodes, the pods that do not run and why, volumes, events, usage. Reads only.
#   cluster-report.sh [namespace whose pods are described, default apps]
set -uo pipefail
namespace=${1:-apps}
part() { printf '\n== %s\n' "$1"; }

part "nodes"
kubectl get nodes -o custom-columns='NODE:.metadata.name,READY:.status.conditions[?(@.type=="Ready")].status,REASON:.status.conditions[?(@.type=="Ready")].reason,HEARTBEAT:.status.conditions[?(@.type=="Ready")].lastHeartbeatTime,MEMORY-PRESSURE:.status.conditions[?(@.type=="MemoryPressure")].status,DISK-PRESSURE:.status.conditions[?(@.type=="DiskPressure")].status,TAINTS:.spec.taints[*].key'
kubectl top nodes
kubectl describe nodes | grep -A8 '^Allocated resources:'

part "pods that are not running"
kubectl get pods -A | grep -vE ' (Running|Completed) '
kubectl -n "$namespace" get pods -o json |
  jq -r '.items[] | select((.status.phase | IN("Running", "Succeeded") | not) or .metadata.deletionTimestamp) | .metadata.name' |
  while read -r pod; do
    printf '\n-- %s\n' "$pod"
    kubectl -n "$namespace" describe pod "$pod" < /dev/null | sed -n '/^Node:/p; /^Status:/p; /^Reason:/p; /^Events:/,$p'
  done

# From the prober's own pod, so a NetworkPolicy that shuts it out shows here too. Names and states
# only. It fails when something runs without a check, or a check fails.
part "monitoring (nightwatch)"
timeout 120 kubectl -n apps exec deployment/nightwatch-prober -- /prober -discover -once -config=/config/checks.yaml

part "volumes, and the node each lives on"
kubectl get pv -o custom-columns='VOLUME:.metadata.name,NAMESPACE:.spec.claimRef.namespace,CLAIM:.spec.claimRef.name,NODE:.spec.nodeAffinity.required.nodeSelectorTerms[0].matchExpressions[0].values[0],PHASE:.status.phase,SIZE:.spec.capacity.storage'
kubectl get pvc -A | awk 'NR == 1 || $3 != "Bound"'

part "last events"
kubectl get events -A --sort-by=.lastTimestamp | tail -n 45
