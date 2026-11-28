# Raspberry Pi Relay Agent — Setup

এই পুরো `pi_relay_agent` ফোল্ডার Pi-তে কপি করো (যেমন `~/pi_relay_agent`), তারপর নিচের ধাপগুলো করো।

Relay map:

| Event        | Relay | BCM / Pin   |
|--------------|-------|-------------|
| ENTRY        | 1     | GPIO17 / 11 |
| EXIT         | 2     | GPIO27 / 13 |
| UNAUTHORIZED | 3     | GPIO22 / 15 |

Relay board: Pi **5V (pin 2)** + **GND (pin 6)**। GPIO 3.3V logic।

---

## 1. Config

```bash
cd ~/pi_relay_agent
cp config.example.env config.env
nano config.env
```

উদাহরণ (`config.env`):

```env
PGHOST=192.168.1.15
PGPORT=5432
PGDATABASE=smart_monitoring_live
PGUSER=postgres
PGPASSWORD=postgres
READER_ID=1
PI_HOST=192.168.1.19
POLL_SECONDS=1
DRY_RUN=0
RETENTION_DAYS=7
CLEANUP_INTERVAL_SECONDS=3600
```

| Key | মান |
|-----|-----|
| `PGHOST` | Windows PC IP (Postgres) |
| `PGPORT` | সাধারণত `5432` |
| `PGDATABASE` | live DB নাম |
| `READER_ID` | যে reader-এর জন্য এই Pi |
| `PI_HOST` | **এই** Pi-র IP |
| `DRY_RUN` | আসল light-এর জন্য `0` |
| `RETENTION_DAYS` | DONE/FAILED row কত দিন পর delete (default 7) |

---

## 2. Packages + venv

GPIO-র জন্য system `lgpio` লাগে — তাই venv অবশ্যই `--system-site-packages`:

```bash
cd ~/pi_relay_agent
sudo apt update
sudo apt install -y python3-venv python3-lgpio python3-gpiozero
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements.txt
chmod +x start_agent.sh
```

চেক:

```bash
.venv/bin/python -c "import lgpio, gpiozero, psycopg; print('imports ok')"
```

---

## 3. Postgres (Windows PC) — একবার

`create_rfid_relay_commands.sql` apply থাকতে হবে। তারপর reader enable:

```sql
UPDATE public.master_rfid_readers
SET pi_host = '192.168.1.19',   -- এই Pi IP
    pi_relay_enabled = true,
    relay_duration_seconds = 10
WHERE reader_id = 1;
```

Optional cleanup function:

```bash
# PC থেকে
psql -h localhost -p 5432 -U postgres -d smart_monitoring_live -f cleanup_rfid_relay_commands.sql
```

(Agent নিজেও প্রতি ঘণ্টায় পুরনো DONE/FAILED delete করে।)

---

## 4. Agent start

```bash
cd ~/pi_relay_agent
pkill -f 'python.*agent.py' 2>/dev/null || true
nohup ./start_agent.sh > agent.log 2>&1 &
tail -f agent.log
```

সফল log উদাহরণ:

```text
[relay] mapped relay 1 -> BCM17 ...
[agent] connecting host=192.168.1.15 port=5432 dbname=smart_monitoring_live ...
[agent] retention_days=7 cleanup_every=3600s
[agent] polling queue for reader_id=1
```

বন্ধ করতে:

```bash
pkill -f 'python.*agent.py'
```

---

## 5. Light test (card ছাড়া)

PC / pgAdmin-এ:

```sql
INSERT INTO public.rfid_relay_commands
  (reader_id, event_type, relay_number, gpio_bcm, duration_seconds, status, source_ref)
VALUES
  (1, 'ENTRY',        1, 17, 5, 'PENDING', 'manual-test-entry'),
  (1, 'EXIT',         2, 27, 5, 'PENDING', 'manual-test-exit'),
  (1, 'UNAUTHORIZED', 3, 22, 5, 'PENDING', 'manual-test-unauth');
```

Pi log-এ `[queue] claimed` / `[relay] ON` দেখা উচিত; ~5 সেকেন্ড পর OFF।

---

## 6. Reboot-এ auto start

Manual `nohup ./start_agent.sh &` কাজ করলেও পুরনো `@reboot start_agent.sh` প্রায়ই fail করে
(network/Postgres এখনও up হয়নি + cron-এ background/nohup নেই)।

`boot_start.sh` ব্যবহার করো — host/port wait করে, তারপর manual-এর মতো `nohup` দিয়ে start করে:

```bash
cd ~/pi_relay_agent
chmod +x boot_start.sh start_agent.sh
(crontab -l 2>/dev/null | grep -v -E 'pi_relay_agent|boot_start'; echo '@reboot /bin/bash /home/spatialty/pi_relay_agent/boot_start.sh') | crontab -
crontab -l
```

চেক: reboot-এর পর `grep '\\[boot\\]' ~/pi_relay_agent/agent.log` এবং `pgrep -af agent.py`।

---

## Troubleshooting

| সমস্যা | করণীয় |
|--------|--------|
| `BadPinFactory` / no lgpio | venv আবার: `python3 -m venv --system-site-packages .venv` + `pip install -r requirements.txt` |
| `Connection refused` port | PC-তে সঠিক `PGPORT` (যেমন 5432), firewall, `listen_addresses` |
| Connect OK কিন্তু light নেই | `pi_relay_enabled = true`, `READER_ID` মিল, `DRY_RUN=0`, wiring |
| Log খালি / পুরনো | `PYTHONUNBUFFERED=1` — `start_agent.sh` এ আছে; `tail -f agent.log` |

Network quick check:

```bash
ping -c 2 192.168.1.15
nc -vz -w 3 192.168.1.15 5432
```
