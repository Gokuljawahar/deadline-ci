#!/usr/bin/env bash
# Bring up host networking to a QEMU QNX VM started with `mkqnximage --run`, then test SSH.
# Safe to run repeatedly.  Usage: scripts/qnx-net.sh [VM_IP]   (default 169.254.33.17)
set -euo pipefail
VM_IP="${1:-169.254.33.17}"
HOST_IP="${HOST_IP:-169.254.33.1/16}"
BR="${BR:-br0}"

if ! ip link show "$BR" >/dev/null 2>&1; then
  echo "Bridge $BR not found. Start the VM first in another terminal:"
  echo "  cd ~/qnxvm && source ~/qnx800/qnxsdp-env.sh && mkqnximage --run"
  exit 1
fi

sudo ip link set "$BR" up
ip -br addr show "$BR" | grep -q "${HOST_IP%/*}" || sudo ip addr add "$HOST_IP" dev "$BR"

echo -n "Waiting for $VM_IP"
for _ in $(seq 30); do
  if ping -c1 -W1 "$VM_IP" >/dev/null 2>&1; then echo " up"; break; fi
  echo -n "."; sleep 1
done

ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5 "root@$VM_IP" uname -a
