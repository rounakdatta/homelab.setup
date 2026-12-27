# When a node's name has to change

It should not: a k3s node's name is in the immutable `nodeAffinity` of every volume on it, so under a new name nothing finds its data. That is why `inventory.yml` fixes the names. If one must change, every volume has to move in the same go.

For each volume pinned to the old name (`kubectl get pv -o json`, at `.spec.nodeAffinity.required.nodeSelectorTerms[].matchExpressions[].values`):

1. `kubectl patch pv <pv> -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'`. Do this for **all of them first**: with `Delete`, step 3 would erase the data instead of moving it.
2. Dump it, put the new name in `nodeAffinity`, and drop `status` and `metadata.{uid,resourceVersion,creationTimestamp,finalizers,managedFields}`. Keep `claimRef` with its `uid`, `capacity`, `accessModes` and `local.path`, or the claim gets a new, empty volume.
3. `kubectl delete pv <pv> --wait=false`, then `kubectl patch pv <pv> -p '{"metadata":{"finalizers":null}}' --type=merge`: a bound volume is protected and does not go by itself.
4. `kubectl apply` the changed one. The claim binds to the same folder again.
5. Pods left on the old node stay in Terminating, as its kubelet is gone: `kubectl delete pod <pod> -n <namespace> --force --grace-period=0`.

Do not delete the old Node object before checking whether it shares an etcd member with the new one (annotation `etcd.k3s.cattle.io/node-name`). k3s finds the member through the Node, so deleting that can remove the only live one, and with it the cluster.
