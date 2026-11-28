#!/usr/bin/env bash
# Run from ~/pi_relay_agent. Uses venv with system-site-packages so gpiozero
# can load OS lgpio (required on Bookworm/Trixie).
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv --system-site-packages .venv
  .venv/bin/pip install -r requirements.txt
fi

export PYTHONUNBUFFERED=1
exec .venv/bin/python -u agent.py
