#!/usr/bin/env python3
"""
Poll / claim rfid_relay_commands for one RFID reader's Raspberry Pi 5,
then pulse the matching relay GPIO for duration_seconds.

Relay map (BCM):
  ENTRY        -> relay 1 / GPIO17
  EXIT         -> relay 2 / GPIO27
  UNAUTHORIZED -> relay 3 / GPIO22
"""

from __future__ import annotations

import os
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row


RELAY_GPIO = {
    1: 17,
    2: 27,
    3: 22,
}


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


@dataclass
class Settings:
    dsn: str
    reader_id: int | None
    pi_host: str | None
    poll_seconds: float
    dry_run: bool
    retention_days: int
    cleanup_interval_seconds: float
    heartbeat_interval_seconds: float


def load_settings() -> Settings:
    root = Path(__file__).resolve().parent
    _load_dotenv(root / "config.env")
    _load_dotenv(root / ".env")

    host = os.environ.get("PGHOST", "localhost")
    port = os.environ.get("PGPORT", "5433")
    db = os.environ.get("PGDATABASE", "smart_monitoring")
    user = os.environ.get("PGUSER", "postgres")
    password = os.environ.get("PGPASSWORD", "postgres")
    dsn = (
        f"host={host} port={port} dbname={db} user={user} password={password}"
    )

    reader_raw = os.environ.get("READER_ID", "").strip()
    reader_id = int(reader_raw) if reader_raw else None
    pi_host = os.environ.get("PI_HOST", "").strip() or None

    if reader_id is None and not pi_host:
        raise SystemExit("Set READER_ID or PI_HOST in config.env")

    return Settings(
        dsn=dsn,
        reader_id=reader_id,
        pi_host=pi_host,
        poll_seconds=max(0.2, float(os.environ.get("POLL_SECONDS", "1"))),
        dry_run=_env_bool("DRY_RUN", True),
        retention_days=max(1, _env_int("RETENTION_DAYS", 7)),
        cleanup_interval_seconds=max(
            60.0, float(os.environ.get("CLEANUP_INTERVAL_SECONDS", "3600"))
        ),
        heartbeat_interval_seconds=max(
            5.0, float(os.environ.get("HEARTBEAT_INTERVAL_SECONDS", "15"))
        ),
    )


class RelayController:
    def __init__(self, dry_run: bool) -> None:
        self.dry_run = dry_run
        self._devices: dict[int, Any] = {}
        if dry_run:
            print("[relay] DRY_RUN=1 — GPIO disabled")
            return
        try:
            from gpiozero import OutputDevice  # type: ignore
        except Exception as exc:  # pragma: no cover
            raise SystemExit(
                f"gpiozero required when DRY_RUN=0: {exc}"
            ) from exc

        # active_high=False is common for opto-isolated relay boards (LOW = ON).
        # Override with RELAY_ACTIVE_HIGH=1 if your module is the opposite.
        active_high = _env_bool("RELAY_ACTIVE_HIGH", False)
        for relay_number, bcm in RELAY_GPIO.items():
            self._devices[relay_number] = OutputDevice(
                bcm,
                active_high=active_high,
                initial_value=False,
            )
            print(
                f"[relay] mapped relay {relay_number} -> BCM{bcm} "
                f"(active_high={active_high})"
            )

    def pulse(self, relay_number: int, duration_seconds: int, event_type: str) -> None:
        bcm = RELAY_GPIO.get(relay_number)
        if bcm is None:
            raise ValueError(f"Unknown relay_number={relay_number}")

        print(
            f"[relay] ON event={event_type} relay={relay_number} "
            f"gpio={bcm} duration={duration_seconds}s"
        )
        if self.dry_run:
            time.sleep(max(0, duration_seconds))
            print(f"[relay] OFF (dry-run) relay={relay_number}")
            return

        device = self._devices[relay_number]
        device.on()
        try:
            time.sleep(max(0, duration_seconds))
        finally:
            device.off()
            print(f"[relay] OFF relay={relay_number}")

    def close(self) -> None:
        for device in self._devices.values():
            try:
                device.off()
                device.close()
            except Exception:
                pass
        self._devices.clear()


def resolve_reader_id(conn: psycopg.Connection, settings: Settings) -> int:
    if settings.reader_id is not None:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT reader_id, reader_name, pi_host, pi_relay_enabled
                FROM public.master_rfid_readers
                WHERE reader_id = %s
                """,
                (settings.reader_id,),
            )
            row = cur.fetchone()
        if row is None:
            raise SystemExit(f"reader_id={settings.reader_id} not found")
        print(
            f"[agent] reader_id={row[0]} name={row[1]} "
            f"pi_host={row[2]} enabled={row[3]}"
        )
        return int(row[0])

    assert settings.pi_host
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT reader_id, reader_name, pi_host, pi_relay_enabled
            FROM public.master_rfid_readers
            WHERE pi_host = %s
            ORDER BY reader_id
            LIMIT 1
            """,
            (settings.pi_host,),
        )
        row = cur.fetchone()
    if row is None:
        raise SystemExit(f"No reader with pi_host={settings.pi_host!r}")
    print(
        f"[agent] reader_id={row[0]} name={row[1]} "
        f"pi_host={row[2]} enabled={row[3]}"
    )
    return int(row[0])


def claim_next(
    conn: psycopg.Connection, reader_id: int
) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            WITH next_cmd AS (
                SELECT command_id
                FROM public.rfid_relay_commands
                WHERE reader_id = %s
                  AND status = 'PENDING'
                ORDER BY created_at, command_id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
            )
            UPDATE public.rfid_relay_commands c
            SET status = 'CLAIMED',
                claimed_at = NOW()
            FROM next_cmd
            WHERE c.command_id = next_cmd.command_id
            RETURNING
                c.command_id,
                c.event_type,
                c.relay_number,
                c.gpio_bcm,
                c.duration_seconds,
                c.source_ref
            """,
            (reader_id,),
        )
        row = cur.fetchone()
    conn.commit()
    return row


def mark_done(conn: psycopg.Connection, command_id: int) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE public.rfid_relay_commands
            SET status = 'DONE',
                completed_at = NOW(),
                error_message = NULL
            WHERE command_id = %s
            """,
            (command_id,),
        )
    conn.commit()


def mark_failed(conn: psycopg.Connection, command_id: int, error: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE public.rfid_relay_commands
            SET status = 'FAILED',
                completed_at = NOW(),
                error_message = %s
            WHERE command_id = %s
            """,
            (error[:500], command_id),
        )
    conn.commit()


def cleanup_old_commands(conn: psycopg.Connection, retention_days: int) -> int:
    """Delete DONE/FAILED rows older than retention_days."""
    with conn.cursor() as cur:
        cur.execute(
            """
            DELETE FROM public.rfid_relay_commands
            WHERE status IN ('DONE', 'FAILED')
              AND completed_at IS NOT NULL
              AND completed_at < NOW() - make_interval(days => %s)
            """,
            (retention_days,),
        )
        deleted = cur.rowcount
    conn.commit()
    if deleted:
        print(f"[cleanup] deleted {deleted} DONE/FAILED rows older than {retention_days}d")
    return deleted


def touch_heartbeat(conn: psycopg.Connection, reader_id: int) -> None:
    """Mark this reader's Pi agent as alive for the dashboard."""
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE public.master_rfid_readers
            SET pi_last_seen_at = NOW()
            WHERE reader_id = %s
            """,
            (reader_id,),
        )
    conn.commit()


def process_one(
    conn: psycopg.Connection,
    reader_id: int,
    relays: RelayController,
) -> bool:
    cmd = claim_next(conn, reader_id)
    if cmd is None:
        return False

    command_id = int(cmd["command_id"])
    event_type = str(cmd["event_type"])
    relay_number = int(cmd["relay_number"])
    duration = int(cmd["duration_seconds"])
    print(
        f"[queue] claimed id={command_id} event={event_type} "
        f"relay={relay_number} source={cmd.get('source_ref')}"
    )
    try:
        relays.pulse(relay_number, duration, event_type)
        mark_done(conn, command_id)
        print(f"[queue] DONE id={command_id}")
    except Exception as exc:
        mark_failed(conn, command_id, str(exc))
        print(f"[queue] FAILED id={command_id}: {exc}", file=sys.stderr)
    return True


def main() -> int:
    settings = load_settings()
    stop = False

    def _stop(*_args: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    relays = RelayController(settings.dry_run)
    safe_dsn = settings.dsn.split("password=")[0] + "password=***"
    print(f"[agent] connecting {safe_dsn}")
    print(
        f"[agent] retention_days={settings.retention_days} "
        f"cleanup_every={settings.cleanup_interval_seconds:.0f}s "
        f"heartbeat_every={settings.heartbeat_interval_seconds:.0f}s"
    )

    reader_id: int | None = None
    next_cleanup_at = 0.0
    next_heartbeat_at = 0.0
    try:
        while not stop:
            try:
                with psycopg.connect(settings.dsn, autocommit=False) as conn:
                    if reader_id is None:
                        reader_id = resolve_reader_id(conn, settings)
                    print(f"[agent] polling queue for reader_id={reader_id}")

                    while not stop:
                        now = time.monotonic()
                        if now >= next_heartbeat_at:
                            try:
                                touch_heartbeat(conn, reader_id)
                            except psycopg.OperationalError:
                                raise
                            except Exception as exc:
                                print(f"[heartbeat] failed: {exc}", file=sys.stderr)
                                conn.rollback()
                            next_heartbeat_at = (
                                now + settings.heartbeat_interval_seconds
                            )

                        if now >= next_cleanup_at:
                            try:
                                cleanup_old_commands(conn, settings.retention_days)
                            except psycopg.OperationalError:
                                raise
                            except Exception as exc:
                                print(f"[cleanup] failed: {exc}", file=sys.stderr)
                                conn.rollback()
                            next_cleanup_at = now + settings.cleanup_interval_seconds

                        try:
                            worked = process_one(conn, reader_id, relays)
                        except psycopg.OperationalError as exc:
                            print(f"[agent] DB lost: {exc}", file=sys.stderr)
                            break
                        if not worked:
                            time.sleep(settings.poll_seconds)
            except psycopg.OperationalError as exc:
                print(f"[agent] connect failed: {exc}", file=sys.stderr)
                if stop:
                    break
                time.sleep(max(5.0, settings.poll_seconds))
    finally:
        relays.close()
        print("[agent] stopped")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
