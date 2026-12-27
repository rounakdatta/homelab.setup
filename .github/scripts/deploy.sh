#!/usr/bin/env bash
# Renders kubernetes/ and applies it to the cluster that kubectl points at.
set -euo pipefail
cd "$(dirname "$0")/../.."
manifest=$(mktemp)
trap 'rm -f "$manifest"' EXIT

# The charts are vendored, so this reads the tree and fetches nothing.
kustomize build --enable-helm kubernetes/ > "$manifest"

# No volume may take its data along when its claim is deleted. New ones are born
# that way (infrastructure/local-path); this is for any that was not.
for pv in $(kubectl get pv -o jsonpath='{.items[?(@.spec.persistentVolumeReclaimPolicy!="Retain")].metadata.name}'); do
  kubectl patch pv "$pv" -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'
done

.github/scripts/replace-immutable.py "$manifest"

# On a new cluster the first pass fails for what depends on CRDs in this same
# manifest, and the second gets it in.
kubectl apply -f "$manifest" || {
  kubectl wait --for=condition=Established crd --all --timeout=60s
  kubectl apply -f "$manifest"
}
