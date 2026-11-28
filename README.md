# RFID Pi Relay Agent

Polls `rfid_relay_commands` for one RFID reader and pulses Raspberry Pi 5 relays.

**Pi-তে পুরো ফোল্ডার কপি করে setup:** দেখো [`SETUP_PI.md`](SETUP_PI.md)।

| Event | Relay | BCM / Pin |
|-------|-------|-----------|
| ENTRY | 1 | GPIO17 / pin 11 |
| EXIT | 2 | GPIO27 / pin 13 |
| UNAUTHORIZED | 3 | GPIO22 / pin 15 |

Power relay board from Pi **5V (pin 2)** and **GND (pin 6)**. GPIO is 3.3V logic.

## Setup on Pi 5

```bash
cd pi_relay_agent
# --system-site-packages: need OS python3-lgpio for real GPIO
python3 -m venv --system-site-packages .venv
source .venv/bin/activate
pip install -r requirements.txt
cp config.example.env config.env
# edit PG* + READER_ID, set DRY_RUN=0
./start_agent.sh
# or: nohup ./start_agent.sh > agent.log 2>&1 &
```

Enable the reader in Postgres first:

```sql
UPDATE public.master_rfid_readers
SET pi_host = '192.168.x.x',   -- this Pi
    pi_relay_enabled = true,
    relay_duration_seconds = 10
WHERE reader_id = 1;
```

## Retention

Finished queue rows (`DONE` / `FAILED`) older than **7 days** are deleted by the agent
(every hour by default). Override with `RETENTION_DAYS` / `CLEANUP_INTERVAL_SECONDS`.

Or run in Postgres:

```sql
SELECT public.cleanup_rfid_relay_commands(7);
-- or apply: sql/cleanup_rfid_relay_commands.sql
```

## Laptop dry-run

```bash
pip install "psycopg[binary]"
set DRY_RUN=1
set READER_ID=1
set PGHOST=localhost
set PGPORT=5432
set PGPASSWORD=postgres
python agent.py
```
