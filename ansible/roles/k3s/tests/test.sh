#!/usr/bin/env bash
# Tries this role on a machine that may be thrown away (it installs k3s there, so a CI runner): a
# first install, a second run that changes nothing, a new setting, and one that k3s cannot start
# with, which has to be undone. The playbook is the real one; only the tailnet is made up.
set -euo pipefail
cd "$(dirname "$0")/../../.."
[ ! -e /usr/local/bin/k3s ] || { echo "k3s is installed here already: not a machine for this test"; exit 1; }

printf '#!/bin/sh\necho 100.64.0.1\n' | sudo install -m 755 /dev/stdin /usr/local/bin/tailscale
sudo ip link add tailscale0 type dummy
sudo ip address add 100.64.0.1/32 dev tailscale0
sudo ip link set tailscale0 up

play() { ansible-playbook playbook.yml --connection local --become --limit kanmani --tags k3s "$@"; }
live() { sudo k3s kubectl get --raw /api/v1/nodes/kanmani/proxy/configz | jq -r ".kubeletconfig | $1"; }
is() { if [ "$2" = "$3" ]; then echo "ok: $1"; else echo "NOT ok: $1: $2, expected $3"; exit 1; fi; }
starts() { sudo journalctl -u k3s --output cat | grep -c '^Starting k3s'; }

echo "== a new machine"
play
is "an overflow kills one process" "$(live .singleProcessOOMKill)" true
is "room for the host" "$(live .systemReserved.memory)" 1536Mi
is "name servers" "$(live .resolvConf)" /etc/rancher/k3s/resolv.conf
is "containerd measures less often" "$(sudo /var/lib/rancher/k3s/data/current/bin/containerd --config /var/lib/rancher/k3s/agent/etc/containerd/config.toml config dump | awk '/stats_collect_period/ {print $3}')" 600
is "Secrets are encrypted" "$(sudo k3s secrets-encrypt status | awk '/^Encryption Status/ {print $3}')" Enabled
is "k3s's own volume provisioner is out" "$(sudo k3s kubectl get deployment -n kube-system local-path-provisioner --ignore-not-found)" ""
# (CoreDNS runs only once the three that may hold an election are at work)
for state in create condition=Available; do sudo k3s kubectl wait -n kube-system deployment/coredns --for=$state --timeout=180s; done
is "nothing is elected" "$(sudo k3s kubectl get leases -n kube-system kube-controller-manager kube-scheduler k3s-cloud-controller-manager --ignore-not-found)" ""
is "it started once" "$(starts)" 1

echo "== again"
play | tee /tmp/again
is "nothing changed" "$(grep -c 'changed=0' /tmp/again)" 1
is "no restart" "$(starts)" 1

echo "== a new setting"
play -e '{"kubelet_reserved": {"system": {"memory": "700Mi"}, "kube": {"memory": "700Mi"}}}'
is "it is in use" "$(live .systemReserved.memory)" 700Mi
is "one restart" "$(starts)" 2

echo "== one it cannot start with"
! play -e '{"kubelet_reserved": {"system": {"memory": "nonsense"}, "kube": {}}}' > /tmp/undone || { echo "NOT ok: it passed"; exit 1; }
grep -o "k3s did not come back with the new settings, so it has the old ones again" /tmp/undone | head -n 1 | grep . || { cat /tmp/undone; exit 1; }
is "the one before is back" "$(live .systemReserved.memory)" 700Mi
is "and it runs" "$(systemctl is-active k3s)" active
