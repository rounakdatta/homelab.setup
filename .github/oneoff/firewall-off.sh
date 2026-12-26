#!/bin/bash
# Break-glass, throwaway branch (never merged). Runs ON a server: switches the
# edge firewall off, now and at boot, and checks that it is gone.
systemctl disable --now homelab-edge-firewall >/dev/null 2>&1
systemctl stop homelab-edge-firewall-undo.timer >/dev/null 2>&1
if nft list table inet homelab_edge >/dev/null 2>&1; then nft delete table inet homelab_edge; fi
if nft list table inet homelab_edge >/dev/null 2>&1; then echo "firewall: still loaded"; exit 1; fi
echo "firewall: off, and off at boot"
