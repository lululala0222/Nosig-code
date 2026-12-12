#!/usr/bin/env python3
"""Append-only pull of results/raw/ from a server (used by scripts/remote.sh pull).

For every remote results/raw/*.jsonl:
  - no local file: copy it;
  - local file is a byte prefix of the remote file: append the missing tail;
  - anything else: refuse and report (never overwrite or truncate local results).
"""
import hashlib
import os
import subprocess
import sys

SSH = ["ssh", "-o", "BatchMode=yes", "-o", "LogLevel=ERROR"]


def ssh(host, command, binary=False):
    proc = subprocess.run(SSH + [host, command], capture_output=True)
    if proc.returncode != 0:
        raise SystemExit(f"ssh {host} failed: {proc.stderr.decode()[-500:]}")
    return proc.stdout if binary else proc.stdout.decode()


def main():
    host, remote_dir, local_dir = sys.argv[1], sys.argv[2], sys.argv[3]
    os.makedirs(local_dir, exist_ok=True)
    listing = ssh(host, f"cd {remote_dir} 2>/dev/null && find . -type f -printf '%s %P\\n' || true")
    status = 0
    for line in listing.splitlines():
        size_s, rel = line.split(" ", 1)
        rsize = int(size_s)
        local = os.path.join(local_dir, rel)
        lsize = os.path.getsize(local) if os.path.exists(local) else 0
        if lsize == rsize and lsize > 0:
            continue
        if lsize > rsize:
            print(f"REFUSED {rel}: local file is longer than the remote one")
            status = 1
            continue
        if lsize > 0:
            with open(local, "rb") as f:
                lhash = hashlib.sha256(f.read()).hexdigest()
            rhash = ssh(host, f"head -c {lsize} {remote_dir}/{rel} | sha256sum").split()[0]
            if lhash != rhash:
                print(f"REFUSED {rel}: local file is not a prefix of the remote file")
                status = 1
                continue
        tail = ssh(host, f"tail -c +{lsize + 1} {remote_dir}/{rel} | head -c {rsize - lsize}", binary=True)
        os.makedirs(os.path.dirname(local) or ".", exist_ok=True)
        with open(local, "ab") as f:
            f.write(tail)
        print(f"pulled {rel}: +{len(tail)} bytes")
    return status


if __name__ == "__main__":
    sys.exit(main())
