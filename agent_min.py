#!/usr/bin/env python3
"""Minimal RFID Pi relay agent (ENTRY/EXIT/UNAUTHORIZED)."""
from __future__ import annotations
import os, signal, sys, time
from pathlib import Path
from typing import Any
import psycopg
from psycopg.rows import dict_row

RELAY_GPIO = {1: 17, 2: 27, 3: 22}

def load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")

class Relays:
    def __init__(self, dry: bool) -> None:
        self.dry = dry
        self.dev: dict[int, Any] = {}
        if dry:
            print("[relay] DRY_RUN=1")
            return
        from gpiozero import OutputDevice
        active_high = env_bool("RELAY_ACTIVE_HIGH", False)
        for n, bcm in RELAY_GPIO.items():
            self.dev[n] = OutputDevice(bcm, active_high=active_high, initial_value=False)
            print(f"[relay] {n}->BCM{bcm}")

    def pulse(self, n: int, sec: int, ev: str) -> None:
        print(f"[relay] ON {ev} relay={n} {sec}s")
        if self.dry:
            time.sleep(max(0, sec))
            print(f"[relay] OFF dry {n}")
            return
        d = self.dev[n]
        d.on()
        try:
            time.sleep(max(0, sec))
        finally:
            d.off()
            print(f"[relay] OFF {n}")

    def close(self) -> None:
        for d in self.dev.values():
            try:
                d.off(); d.close()
            except Exception:
                pass

def main() -> int:
    root = Path(__file__).resolve().parent
    load_dotenv(root / "config.env")
    load_dotenv(root / ".env")
    host = os.environ.get("PGHOST", "localhost")
    port = os.environ.get("PGPORT", "5433")
    db = os.environ.get("PGDATABASE", "smart_monitoring")
    user = os.environ.get("PGUSER", "postgres")
    pw = os.environ.get("PGPASSWORD", "postgres")
    dsn = f"host={host} port={port} dbname={db} user={user} password={pw}"
    reader_id = int(os.environ.get("READER_ID", "0") or "0")
    pi_host = (os.environ.get("PI_HOST") or "").strip() or None
    poll = max(0.2, float(os.environ.get("POLL_SECONDS", "1")))
    dry = env_bool("DRY_RUN", True)
    if reader_id <= 0 and not pi_host:
        raise SystemExit("Set READER_ID or PI_HOST")
    stop = False
    def _stop(*_a):
        nonlocal stop
        stop = True
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    relays = Relays(dry)
    print(f"[agent] connect {host}:{port}/{db}")
    try:
        with psycopg.connect(dsn, autocommit=False) as conn:
            if reader_id <= 0:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT reader_id FROM public.master_rfid_readers WHERE pi_host=%s ORDER BY reader_id LIMIT 1",
                        (pi_host,),
                    )
                    row = cur.fetchone()
                if not row:
                    raise SystemExit(f"No reader for pi_host={pi_host}")
                reader_id = int(row[0])
            print(f"[agent] polling reader_id={reader_id}")
            while not stop:
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute(
                        """
                        WITH n AS (
                          SELECT command_id FROM public.rfid_relay_commands
                          WHERE reader_id=%s AND status='PENDING'
                          ORDER BY created_at, command_id
                          FOR UPDATE SKIP LOCKED LIMIT 1
                        )
                        UPDATE public.rfid_relay_commands c
                        SET status='CLAIMED', claimed_at=NOW()
                        FROM n WHERE c.command_id=n.command_id
                        RETURNING c.command_id, c.event_type, c.relay_number, c.duration_seconds
                        """,
                        (reader_id,),
                    )
                    cmd = cur.fetchone()
                conn.commit()
                if not cmd:
                    time.sleep(poll)
                    continue
                cid = int(cmd["command_id"])
                try:
                    relays.pulse(int(cmd["relay_number"]), int(cmd["duration_seconds"]), str(cmd["event_type"]))
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE public.rfid_relay_commands SET status='DONE', completed_at=NOW(), error_message=NULL WHERE command_id=%s",
                            (cid,),
                        )
                    conn.commit()
                    print(f"[queue] DONE {cid}")
                except Exception as exc:
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE public.rfid_relay_commands SET status='FAILED', completed_at=NOW(), error_message=%s WHERE command_id=%s",
                            (str(exc)[:500], cid),
                        )
                    conn.commit()
                    print(f"[queue] FAILED {cid}: {exc}", file=sys.stderr)
    finally:
        relays.close()
        print("[agent] stopped")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
