#!/usr/bin/env bash
# How is this machine? Memory, disk, k3s and what weighs on them. Reads only, and needs no API
# server: when that is what is failing, this is what can still say why.
#   ssh control bash -s < .github/scripts/node-doctor.sh
# The log it lands in is public: never print a listening port, a package's version or an address.
set -u
part() { printf '\n== %s\n' "$1"; }
unit=k3s
systemctl cat k3s > /dev/null 2>&1 || unit=k3s-agent
kc() { timeout 20 k3s kubectl "$@" 2> /dev/null; }

part "load, and the share of time something waited for CPU, disk or memory"
uptime
nproc | sed 's/$/ CPUs/'
for r in cpu io memory; do printf '%-7s' "$r"; head -n 1 "/proc/pressure/$r"; done

part "memory (MB)"
free -m
grep -E 'SReclaimable|SUnreclaim|PageTables|Committed_AS' /proc/meminfo
swapon --show
sysctl vm.swappiness vm.page-cluster vm.watermark_scale_factor vm.overcommit_memory

part "$unit"
systemctl show "$unit" -p ActiveState -p NRestarts -p ActiveEnterTimestamp -p MemoryCurrent -p MemoryPeak -p CPUWeight
[ "$unit" != k3s ] || curl -s --max-time 5 http://127.0.0.1:2381/metrics | awk '
  /^etcd_disk_(wal_fsync|backend_commit)_duration_seconds_(sum|count)/ { v[$1] = $2 }
  END { for (k in v) if (k ~ /_sum$/) { c = k; sub(/_sum$/, "_count", c); if (v[c] > 0) printf "%s: %.1f ms on average\n", substr(k, 1, length(k) - 21), 1000 * v[k] / v[c] } }'
grep -hvE '^\s*(#|$)|token|secret|password|key|nameserver' /etc/rancher/k3s/config.yaml /etc/rancher/k3s/config.yaml.d/*.yaml 2> /dev/null
kc get --raw "/api/v1/nodes/$(hostname)/proxy/configz" |
  jq -c '.kubeletconfig | {memorySwap, systemReserved, kubeReserved, evictionHard, singleProcessOOMKill, shutdownGracePeriod}'

part "why it last exited (3 hours)"
journalctl -u "$unit" --since '-3 hours' --no-pager | grep -B4 -E 'service: (Main process exited|Failed with result|Scheduled restart)' | grep -vE 'request stats|took too long' | tail -n 30

part "its errors (2 hours)"
journalctl -u "$unit" --since '-2 hours' --no-pager | grep -iE 'panic|fatal|oom|out of memory|failed to|timed out|leader|etcd|database|certificate' | tail -n 40

part "processes the kernel killed for memory"
dmesg -T | grep -iE 'oom|out of memory|killed process' | tail -n 12

part "processes by CPU, then by memory"
top -bn1 -o %CPU | sed -n '7,14p'
top -bn1 -o %MEM | sed -n '8,18p'

part "who reads and writes the disk (MB in 5 s)"
io() { for p in /proc/[0-9]*; do awk -v pid="${p#/proc/}" '/^(read|write)_bytes/ { n += $2 } END { print pid, n }' "$p/io" 2> /dev/null; done | sort; }
before=$(io); sleep 5
join <(echo "$before") <(io) | awk '$3 > $2 { printf "%d %s\n", ($3 - $2) / 1048576, $1 }' | sort -rn | head -n 10 |
  while read -r mb pid; do echo "$mb  $(tr '\0' ' ' < "/proc/$pid/cmdline" | cut -c1-90)"; done

part "limits and weights of the pods and the host's services"
for c in kubepods.slice system.slice "system.slice/$unit.service" user.slice; do
  d=/sys/fs/cgroup/$c
  [ ! -d "$d" ] || echo "$c: $(($(cat "$d/memory.current") >> 20)) MB, limit $(cat "$d/memory.max"), swap limit $(cat "$d/memory.swap.max"), CPU weight $(cat "$d/cpu.weight")"
done

part "the host's services by memory (MB, page cache included)"
for u in $(systemctl list-units --type=service --state=running --no-legend --plain | awk '{print $1}'); do
  m=$(systemctl show -p MemoryCurrent --value "$u")
  case $m in '' | *[!0-9]*) ;; *) echo "$((m >> 20)) $u" ;; esac
done | sort -rn | head -n 18

part "pods by memory, and what this node has promised"
kc top pods -A --sort-by=memory | head -n 22
kc describe node "$(hostname)" | sed -n '/^Allocated resources:/,/^Events:/p' | head -n 10

part "disk"
df -h / /var/lib/rancher | sort -u
timeout 60 du -xsBM /var/log /home /root /tmp /var/tmp /var/cache 2> /dev/null | sort -n
timeout 120 du -xBG -d1 /var/lib/rancher/k3s /var/lib/rancher/k3s/agent 2> /dev/null | sort -n | tail -n 8

part "volumes (MB), and their biggest files"
timeout 120 du -xBM -d1 /var/lib/rancher/k3s/storage 2> /dev/null | sort -n | tail -n 12
timeout 120 find /var/lib/rancher/k3s/storage -xdev -maxdepth 3 -type f -size +20M -printf '%s\t%p\n' 2> /dev/null |
  sort -rn | head -n 12 | awk -F'\t' '{ printf "%8.0f  %s\n", $1 / 1048576, $2 }'

part "container images, and their daily cleanup"
echo "$(k3s crictl images -q | wc -l) images"
tail -n 4 /var/log/homelab-disk-hygiene.log

part "containers that are not running"
k3s crictl ps -a | awk 'NR == 1 || !/ Running /' | cut -c1-160 | head -n 30
