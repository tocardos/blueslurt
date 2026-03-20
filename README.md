# BLE Scanner

A real-time Bluetooth Low Energy scanner with a web dashboard, built for Linux (tested on Raspberry Pi 5). Captures raw HCI advertisement packets, decodes manufacturer-specific and service data payloads, and streams live updates to the browser via WebSocket.

---

## Features

- **Real-time scanning** using raw HCI socket access (no BlueZ DBUS, no Bleak)
- **Live web dashboard** — list view, by-brand view, sortable, searchable
- **Detail panel** — RSSI history chart, live distance estimate, full BLE payload decoded AD-record by AD-record
- **Apple protocol decoding** — Nearby (Continuity), FindMy, AirDrop, Handoff, AirPods proximity, HomeKit, iBeacon, AirPlay, Hey Siri
- **Service UUID decoding** — 30+ well-known 16-bit UUIDs including Google Nearby Presence (`0xFCF1`), Exposure Notification (`0xFD6F`), Eddystone (`0xFEAA`), Fast Pair (`0xFE9F`), battery, heart rate, cycling
- **Manufacturer lookup** from the official Bluetooth Company Identifiers JSON
- **SQLite persistence** — devices, RSSI history, Apple TLV data, service UUIDs survive restarts
- **Automatic expiry** — random-address devices expire after 5 min, named devices after 30 min
- **Distance calibration wizard** — multi-device, multi-step least-squares fit of the path-loss model, saved to `calibration.json`

---

## Project structure

```
ble-scanner/
├── app.py                          # Flask + Flask-SocketIO web server, all routes
├── hci_scanner.py                  # Raw HCI packet capture and AD structure parser
├── calibration.py                  # Path-loss model fitting and session management
├── bluetooth_utils.py              # HCI socket helpers (enable scan, parse events)
├── device_apple.py                 # Apple company ID, BLE packet types, device signatures
├── manufacturer_loader.py          # Loads Bluetooth-Company-Identifiers.json
├── Bluetooth-Company-Identifiers.json
├── calibration.json                # Written after calibration (auto-generated)
├── ble_scanner.db                  # SQLite database (auto-generated)
├── static/
│   ├── css/style.css
│   └── js/app.js
└── templates/
    ├── index.html                  # Main scanner dashboard
    └── calibrate.html              # Distance calibration wizard
```

---

## Requirements

### Hardware

- Raspberry Pi 4 or 5 (any Linux host with a BLE adapter works)
- Bluetooth adapter with BLE support (the Pi's built-in adapter is fine)

### System packages

```bash
sudo apt update
sudo apt install python3-pip python3-venv bluez libbluetooth-dev
```

### Python packages

```bash
pip install flask flask-socketio pybluez
```

> `pybluez` requires `libbluetooth-dev` to build. If the pip install fails, try `pip install pybluez --no-binary :all:`.

---

## Running

The scanner opens a raw HCI socket, which requires either `root` or the `cap_net_raw` capability.

### Option A — run as root (simplest)

```bash
sudo python3 app.py
```

### Option B — grant capability to Python (no sudo needed after)

```bash
sudo setcap cap_net_raw,cap_net_admin+eip $(readlink -f $(which python3))
python3 app.py
```

Then open **http://localhost:5001** in a browser (or `http://<pi-ip>:5001` from another machine on the same network).

---

## Configuration

All tunables are at the top of `app.py`:

| Constant | Default | Description |
|---|---|---|
| `MAX_RANDOM_AGE` | `5` min | How long to keep random-address devices |
| `MAX_NORMAL_AGE` | `30` min | How long to keep named/public devices |
| `RSSI_LIMIT` | `50` | Max RSSI history entries kept per device |
| `CLEANUP_INTERVAL` | `30` s | How often the expiry sweep runs |

Port is set in the last line of `app.py` (`port=5001`).

---

## Distance estimation

Distance is estimated using the log-distance path-loss model:

```
distance = 10 ^ ((RSSI₀ − RSSI) / (10 · n))
```

Where:
- **`RSSI₀`** — reference signal strength at exactly 1 metre (default: −59 dBm)
- **`n`** — path-loss exponent, environment-dependent (default: 2.0)

| Environment | Typical n |
|---|---|
| Free space / open air | 2.0 |
| Light obstacles / corridor | 2.5 – 3.0 |
| Typical indoor office | 3.0 – 3.5 |
| Dense walls / furniture | 3.5 – 4.5 |

If the advertising device broadcasts a TX Power AD record, that value is used as `RSSI₀` automatically, giving a more accurate per-device estimate.

### Calibration

Navigate to **http://localhost:5001/calibrate** to run the calibration wizard:

1. Select 2+ devices from different manufacturers (more = better averaged result)
2. Configure distance steps (default: 1, 2, 3, 5, 8 m)
3. Place all devices at each distance and click **Measure** — the wizard collects 8 seconds of RSSI readings per step
4. Review the per-device R² fit quality and the fitted curve
5. Optionally fine-tune `n` and `RSSI₀` manually before saving

Results are saved to `calibration.json` and applied immediately to all future distance estimates without a restart.

---

## Database

SQLite, stored as `ble_scanner.db` in the working directory.

| Table | Contents |
|---|---|
| `devices` | One row per address — name, RSSI, TX power, manufacturer, Apple type, estimated distance, first/last seen, beacon count, random flag, raw payload hex, decoded AD records JSON |
| `rssi_history` | Per-device RSSI time-series (capped at `RSSI_LIMIT` entries) |
| `apple_data` | Decoded Apple TLV payload fields |
| `service_uuids` | Service UUIDs advertised by each device |

The schema is created automatically on first run. New columns added in later versions are applied via a safe `ALTER TABLE` migration in `migrate_database()`.

---

## API

All endpoints return JSON.

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/devices` | All devices, ordered by last seen |
| `GET` | `/api/device/<address>` | Single device with full RSSI history |
| `GET` | `/api/stats` | Total count, active count, brand breakdown |
| `GET` | `/api/calibration/current` | Active calibration parameters |
| `POST` | `/api/calibration/start` | Begin a calibration session `{addresses, steps}` |
| `POST` | `/api/calibration/measure` | Start collecting RSSI for current step |
| `POST` | `/api/calibration/next` | Advance to next distance step |
| `POST` | `/api/calibration/fit` | Run least-squares fit, return results |
| `POST` | `/api/calibration/save` | Persist fitted parameters `{n, rssi_0}` |
| `POST` | `/api/calibration/reset` | Restore factory defaults |

### WebSocket events

| Direction | Event | Payload |
|---|---|---|
| Server → client | `device_updated` | `{address, rssi, estimated_distance, last_seen, name}` |
| Server → client | `devices_cleaned` | `{deleted}` |
| Server → client | `devices_cleared` | `{}` |
| Server → client | `cal_progress` | `{seconds_remaining, step_counts}` |
| Server → client | `cal_step_done` | `{step_idx}` |
| Client → server | `clear_devices` | clears the database |

---

## Notes on Google Nearby Presence (`0xFCF1`) and Exposure Notification (`0xFD6F`)

These payloads are **intentionally limited in what can be decoded**:

- The frame type and version/flags bytes are readable
- The remainder is either a rotating salt or AES-encrypted identity — the encryption key is only held by paired devices or a health authority backend
- It is therefore not possible to identify which specific device or user is advertising these packets

The same applies to iOS `Find My` advertisements — the payload rotates and is encrypted.

If a device also advertises `0xFE9F` (Google Fast Pair), the 3-byte model ID in that payload can be looked up against Google's public Fast Pair device registry at `https://nearbydevices-pa.googleapis.com/v1/device/{model_id_hex}` to identify the exact device model and manufacturer.

Xiaomi / Mi Home devices typically advertise service UUID `0xFE95` with a structured payload containing a device type ID mappable to the Xiaomi device catalogue.

---

## Systemd service (optional)

To run the scanner automatically on boot:

```ini
# /etc/systemd/system/ble-scanner.service
[Unit]
Description=BLE Scanner
After=network.target bluetooth.target

[Service]
WorkingDirectory=/home/pi/ble-scanner
ExecStart=/usr/bin/python3 app.py
Restart=on-failure
User=root

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable ble-scanner
sudo systemctl start ble-scanner
```

---

## Licence

The code is released under the European Public Licence European Union Public Licence - European Commission
