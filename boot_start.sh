#!/usr/bin/env bash
# Called from cron @reboot or systemd. Matches manual start (nohup + background).
set -u
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
LOG="$ROOT/agent.log"

{
  echo "[boot] $(date -Iseconds) boot_start begin"
  # Wait for LAN / Postgres host (WiFi can take >20s after reboot)
  HOST="$(grep -E '^PGHOST=' config.env 2>/dev/null | cut -d= -f2- | tr -d '\r' | head -1)"
  HOST="${HOST:-192.168.1.15}"
  PORT="$(grep -E '^PGPORT=' config.env 2>/dev/null | cut -d= -f2- | tr -d '\r' | head -1)"
  PORT="${PORT:-5432}"

  for i in $(seq 1 90); do
    if ping -c1 -W2 "$HOST" >/dev/null 2>&1; then
      echo "[boot] host $HOST reachable after ${i}s"
      break
    fi
    sleep 2
  done

  for i in $(seq 1 60); do
    if nc -z -w2 "$HOST" "$PORT" 2>/dev/null; then
      echo "[boot] $HOST:$PORT open after ${i} tries"
      break
    fi
    sleep 2
  done

  pkill -f 'python.*agent.py' 2>/dev/null || true
  sleep 1
  nohup "$ROOT/start_agent.sh" >> "$LOG" 2>&1 &
  echo "[boot] agent started pid=$!"
} >> "$LOG" 2>&1
