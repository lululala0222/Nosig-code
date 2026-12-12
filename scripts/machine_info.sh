#!/usr/bin/env bash
# Records the machine a result came from: results/machine/<hostname>.txt (committed).
set -uo pipefail
cd "$(dirname "$0")/.."
out="results/machine/$(hostname).txt"
mkdir -p results/machine
{
  echo "# machine info for $(hostname), $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo; echo "## lscpu";                         lscpu
  echo; echo "## lscpu -p=CPU,CORE,SOCKET,NODE"; lscpu -p=CPU,CORE,SOCKET,NODE
  echo; echo "## nproc";                         nproc
  echo; echo "## free -g";                       free -g
  echo; echo "## gcc --version";                 (gcc --version 2>&1 || echo "gcc not found")
  echo; echo "## g++ --version";                 (g++ --version 2>&1 || echo "g++ not found")
  echo; echo "## uname -a";                      uname -a
  echo; echo "## uptime";                        uptime
  echo; echo "## governor";                      (cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null || echo "n/a")
  echo; echo "## nvidia-smi"
  if command -v nvidia-smi >/dev/null; then nvidia-smi 2>&1; else echo "nvidia-smi not present"; fi
} > "$out"
echo "wrote $out"
