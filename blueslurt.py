#!/usr/bin/env python3
"""
BLE Scanner Web Application - Enhanced
Improvements over previous version:
  1. Details panel receives live RSSI updates via SocketIO broadcast
  2. raw_payload_hex + ad_records stored and served per device
  3. decoded_service_data stored and served per device
  4. local_name correctly surfaced from scanner (device.name set by scanner)
"""

from flask import Flask, render_template, jsonify, request
from flask_socketio import SocketIO, emit
import threading
import time
import struct
import uuid as uuid_lib
from datetime import datetime, timedelta
from collections import defaultdict
import json
import sqlite3

from calibration import (
    CalibrationSession, load_calibration, save_calibration,
    estimate_distance, MEASURE_DURATION
)

try:
    from hci_scanner import HCIBluetoothScanner
    HCI_SCANNER_AVAILABLE = True
except ImportError:
    HCI_SCANNER_AVAILABLE = False

try:
    from device_apple import APPLE_COMPANY_ID
except ImportError:
    APPLE_COMPANY_ID = 0x004C

try:
    from manufacturer_loader import load_manufacturer_ids_json
    MANUFACTURER_IDS = load_manufacturer_ids_json("Bluetooth-Company-Identifiers.json")
except:
    MANUFACTURER_IDS = {0x004C: "Apple, Inc.", 0x0006: "Microsoft", 0x012D: "Sony Corporation"}

app = Flask(__name__)
app.config['SECRET_KEY'] = 'ble_key'
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading', ping_timeout=60)

MAX_RANDOM_AGE = 5
MAX_NORMAL_AGE = 30
RSSI_LIMIT = 50
CLEANUP_INTERVAL = 30

scanning_active = True
db_lock = threading.Lock()

# Calibration — loaded once at startup, updated when user saves
calib_session = CalibrationSession()
CAL_N, CAL_RSSI_0 = load_calibration()


def init_database():
    with sqlite3.connect('ble_scanner.db') as conn:
        c = conn.cursor()
        c.execute('''CREATE TABLE IF NOT EXISTS devices (
            address TEXT PRIMARY KEY,
            name TEXT,
            rssi INTEGER,
            tx_power INTEGER,
            manufacturer_name TEXT,
            apple_type TEXT,
            apple_device_type TEXT,
            apple_packet_type TEXT,
            estimated_distance REAL,
            first_seen TIMESTAMP,
            last_seen TIMESTAMP,
            beacon_count INTEGER DEFAULT 0,
            is_random_address BOOLEAN DEFAULT 0,
            raw_payload_hex TEXT,
            ad_records_json TEXT,
            decoded_service_data_json TEXT
        )''')
        c.execute('''CREATE TABLE IF NOT EXISTS rssi_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            address TEXT,
            rssi INTEGER,
            timestamp TIMESTAMP,
            FOREIGN KEY (address) REFERENCES devices(address) ON DELETE CASCADE)''')
        c.execute('''CREATE TABLE IF NOT EXISTS apple_data (
            address TEXT PRIMARY KEY,
            data_json TEXT,
            FOREIGN KEY (address) REFERENCES devices(address) ON DELETE CASCADE)''')
        c.execute('''CREATE TABLE IF NOT EXISTS service_uuids (
            address TEXT,
            service_uuid TEXT,
            FOREIGN KEY (address) REFERENCES devices(address) ON DELETE CASCADE)''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_last_seen ON devices(last_seen)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_random ON devices(is_random_address)')
        conn.commit()


def migrate_database():
    """Add new columns if they don't exist (safe migration)."""
    with sqlite3.connect('ble_scanner.db') as conn:
        c = conn.cursor()
        for col, coltype in [
            ('raw_payload_hex', 'TEXT'),
            ('ad_records_json', 'TEXT'),
            ('decoded_service_data_json', 'TEXT'),
        ]:
            try:
                c.execute(f'ALTER TABLE devices ADD COLUMN {col} {coltype}')
                conn.commit()
                print(f"  Migrated: added column '{col}'")
            except sqlite3.OperationalError:
                pass  # Column already exists


def is_random_mac(address):
    try:
        return (int(address.split(':')[0], 16) & 0x02) != 0
    except:
        return False


def get_apple_packet_name(apple_type):
    mapping = {
        'Nearby': 'Nearby (Continuity)', 'Find My': 'FindMy Network',
        'Handoff': 'Handoff/Universal Clipboard', 'AirDrop': 'AirDrop',
        'WiFi Join': 'WiFi Password Sharing', 'Hotspot': 'Instant Hotspot',
        'Siri': 'Hey Siri', 'HomeKit': 'HomeKit Accessory',
        'Apple Watch': 'Apple Watch (Continuity)', 'AirPods': 'AirPods Proximity',
        'AirPods Pro': 'AirPods Pro Proximity', 'iBeacon': 'iBeacon Protocol',
        'AirPlay': 'AirPlay Target'
    }
    return mapping.get(apple_type, apple_type)


def identify_device(data):
    # Prefer real name from advertisement
    if data['name'] and data['name'] not in ['Unknown', '']:
        return data['name']
    if data.get('apple_device_type'):
        return data['apple_device_type']
    if data.get('apple_type'):
        return f"Apple {data['apple_type']}"

    uuids = data.get('service_uuids', [])
    uuids_str = str(uuids).lower()
    if '180d' in uuids_str:
        return "Heart Rate Monitor"
    if '180a' in uuids_str:
        return "Fitness Tracker"
    if '180f' in uuids_str:
        return "Smart Device (Battery)"
    if '1816' in uuids_str:
        return "Cycling Sensor"
    if 'fcf1' in uuids_str:
        return "Nearby Presence Device"
    if 'fd6f' in uuids_str:
        return "COVID-19 Exposure Device"
    if 'feaa' in uuids_str:
        return "Eddystone Beacon"
    if 'fe9f' in uuids_str:
        return "Google Fast Pair Device"

    if data.get('manufacturer_name'):
        return f"{data['manufacturer_name']} Device"
    if data.get('is_random_address'):
        return "Random BLE Device"
    return "BLE Device"


class DB:
    @staticmethod
    def add_or_update(data):
        with sqlite3.connect('ble_scanner.db') as conn:
            c = conn.cursor()
            addr = data['address']
            is_rand = is_random_mac(addr)
            name = identify_device(data)

            c.execute('SELECT beacon_count FROM devices WHERE address = ?', (addr,))
            r = c.fetchone()

            ad_records_json = json.dumps(data.get('ad_records', []))
            decoded_svc_json = json.dumps(data.get('decoded_service_data', []))

            if r:
                cnt = r[0] + 1
                c.execute('''UPDATE devices SET name=?, rssi=?, tx_power=?, manufacturer_name=?,
                    apple_type=?, apple_device_type=?, apple_packet_type=?, estimated_distance=?,
                    last_seen=?, beacon_count=?,
                    raw_payload_hex=?, ad_records_json=?, decoded_service_data_json=?
                    WHERE address=?''',
                    (name, data['rssi'], data.get('tx_power'), data.get('manufacturer_name'),
                     data.get('apple_type'), data.get('apple_device_type'),
                     data.get('apple_packet_type'), data.get('estimated_distance'),
                     datetime.now(), cnt,
                     data.get('raw_payload_hex'), ad_records_json, decoded_svc_json,
                     addr))
            else:
                c.execute('''INSERT INTO devices (address, name, rssi, tx_power, manufacturer_name,
                    apple_type, apple_device_type, apple_packet_type, estimated_distance,
                    first_seen, last_seen, beacon_count, is_random_address,
                    raw_payload_hex, ad_records_json, decoded_service_data_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)''',
                    (addr, name, data['rssi'], data.get('tx_power'), data.get('manufacturer_name'),
                     data.get('apple_type'), data.get('apple_device_type'),
                     data.get('apple_packet_type'), data.get('estimated_distance'),
                     datetime.now(), datetime.now(), is_rand,
                     data.get('raw_payload_hex'), ad_records_json, decoded_svc_json))

            c.execute('INSERT INTO rssi_history (address, rssi, timestamp) VALUES (?, ?, ?)',
                      (addr, data['rssi'], datetime.now()))

            c.execute('''DELETE FROM rssi_history WHERE address = ? AND id NOT IN (
                SELECT id FROM rssi_history WHERE address = ? ORDER BY timestamp DESC LIMIT ?)''',
                (addr, addr, RSSI_LIMIT))

            if data.get('apple_additional_data'):
                c.execute('INSERT OR REPLACE INTO apple_data (address, data_json) VALUES (?, ?)',
                          (addr, json.dumps(data['apple_additional_data'])))

            if data.get('service_uuids'):
                c.execute('DELETE FROM service_uuids WHERE address = ?', (addr,))
                for u in data['service_uuids']:
                    c.execute('INSERT INTO service_uuids (address, service_uuid) VALUES (?, ?)',
                              (addr, str(u)))
            conn.commit()

    @staticmethod
    def get_all():
        with sqlite3.connect('ble_scanner.db') as conn:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            c.execute('SELECT * FROM devices ORDER BY last_seen DESC')
            devs = []
            for row in c.fetchall():
                d = dict(row)
                c.execute('SELECT rssi, timestamp FROM rssi_history WHERE address = ? ORDER BY timestamp ASC',
                          (d['address'],))
                d['rssi_history'] = [{'rssi': r['rssi'], 'time': r['timestamp']} for r in c.fetchall()]
                c.execute('SELECT data_json FROM apple_data WHERE address = ?', (d['address'],))
                ar = c.fetchone()
                d['apple_data'] = json.loads(ar['data_json']) if ar else {}
                c.execute('SELECT service_uuid FROM service_uuids WHERE address = ?', (d['address'],))
                d['service_uuids'] = [r['service_uuid'] for r in c.fetchall()]
                # Parse JSON blob fields
                d['ad_records'] = json.loads(d.get('ad_records_json') or '[]')
                d['decoded_service_data'] = json.loads(d.get('decoded_service_data_json') or '[]')
                devs.append(d)
            return devs

    @staticmethod
    def get_one(addr):
        with sqlite3.connect('ble_scanner.db') as conn:
            conn.row_factory = sqlite3.Row
            c = conn.cursor()
            c.execute('SELECT * FROM devices WHERE address = ?', (addr,))
            row = c.fetchone()
            if not row:
                return None
            d = dict(row)
            c.execute('SELECT rssi, timestamp FROM rssi_history WHERE address = ? ORDER BY timestamp ASC', (addr,))
            d['rssi_history'] = [{'rssi': r['rssi'], 'time': r['timestamp']} for r in c.fetchall()]
            c.execute('SELECT data_json FROM apple_data WHERE address = ?', (addr,))
            ar = c.fetchone()
            d['apple_data'] = json.loads(ar['data_json']) if ar else {}
            c.execute('SELECT service_uuid FROM service_uuids WHERE address = ?', (addr,))
            d['service_uuids'] = [r['service_uuid'] for r in c.fetchall()]
            d['ad_records'] = json.loads(d.get('ad_records_json') or '[]')
            d['decoded_service_data'] = json.loads(d.get('decoded_service_data_json') or '[]')
            return d

    @staticmethod
    def cleanup():
        with sqlite3.connect('ble_scanner.db') as conn:
            c = conn.cursor()
            rand_cut = datetime.now() - timedelta(minutes=MAX_RANDOM_AGE)
            c.execute('DELETE FROM devices WHERE is_random_address = 1 AND last_seen < ?', (rand_cut,))
            r_del = c.rowcount
            norm_cut = datetime.now() - timedelta(minutes=MAX_NORMAL_AGE)
            c.execute('DELETE FROM devices WHERE is_random_address = 0 AND last_seen < ?', (norm_cut,))
            n_del = c.rowcount
            conn.commit()
            if r_del > 0 or n_del > 0:
                print(f"🧹 Cleaned {r_del} random + {n_del} stale")
            return r_del + n_del

    @staticmethod
    def clear():
        with sqlite3.connect('ble_scanner.db') as conn:
            c = conn.cursor()
            c.execute('DELETE FROM devices')
            c.execute('DELETE FROM rssi_history')
            c.execute('DELETE FROM apple_data')
            c.execute('DELETE FROM service_uuids')
            conn.commit()


def parse_device(dev, adv):
    data = {
        'address': dev.address,
        'name': dev.name or '',       # scanner now sets this from local_name
        'rssi': adv.rssi,
        'tx_power': adv.tx_power,
        'manufacturer_name': None,
        'apple_type': None,
        'apple_device_type': None,
        'apple_packet_type': None,
        'apple_additional_data': {},
        'service_uuids': [],
        'estimated_distance': None,
        # New fields
        'raw_payload_hex': getattr(adv, 'raw_payload_hex', None),
        'ad_records': getattr(adv, 'ad_records', []),
        'decoded_service_data': getattr(adv, 'decoded_service_data', []),
    }

    if hasattr(adv, 'manufacturer_data') and adv.manufacturer_data:
        for cid in adv.manufacturer_data:
            if cid in MANUFACTURER_IDS:
                data['manufacturer_name'] = MANUFACTURER_IDS[cid]
                break

    if hasattr(adv, 'apple_type') and adv.apple_type:
        data['apple_type'] = adv.apple_type
        data['apple_packet_type'] = get_apple_packet_name(adv.apple_type)

    if hasattr(adv, 'apple_device_type') and adv.apple_device_type:
        data['apple_device_type'] = adv.apple_device_type

    if hasattr(adv, 'apple_additional_data') and adv.apple_additional_data:
        data['apple_additional_data'] = adv.apple_additional_data

    if hasattr(adv, 'service_uuids') and adv.service_uuids:
        data['service_uuids'] = [str(u) for u in adv.service_uuids]

    if data['rssi']:
        data['estimated_distance'] = estimate_distance(
            data['rssi'],
            tx_power=data.get('tx_power'),
            n=CAL_N,
            rssi_0=CAL_RSSI_0,
        )
    return data


class Scanner:
    def __init__(self):
        self.scanner = None
        self.thread = None

    def start(self):
        if HCI_SCANNER_AVAILABLE:
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()

    def _run(self):
        try:
            self.scanner = HCIBluetoothScanner(detection_callback=self._callback)
            self.scanner.start_scanning()
            print("✓ Scanner started")
            while scanning_active:
                time.sleep(1)
        except Exception as e:
            print(f"Scanner error: {e}")

    def _callback(self, dev, adv):
        if not scanning_active:
            return
        try:
            data = parse_device(dev, adv)
            with db_lock:
                DB.add_or_update(data)
            # Feed calibration session if active
            calib_session.record_rssi(dev.address, adv.rssi)
            # Emit live update so detail panel stays in sync
            socketio.emit('device_updated', {
                'address': data['address'],
                'rssi': data['rssi'],
                'estimated_distance': data['estimated_distance'],
                'last_seen': datetime.now().isoformat(),
                'name': data['name'],
            })
        except Exception as e:
            print(f"Process error: {e}")


def cleanup_worker():
    while True:
        time.sleep(CLEANUP_INTERVAL)
        try:
            with db_lock:
                deleted = DB.cleanup()
                if deleted > 0:
                    socketio.emit('devices_cleaned', {'deleted': deleted})
        except Exception as e:
            print(f"Cleanup error: {e}")


@app.route('/')
def index():
    return render_template('index2.html')


@app.route('/api/devices')
def get_devices():
    with db_lock:
        devs = DB.get_all()
    return jsonify({'devices': devs, 'count': len(devs)})


@app.route('/api/device/<address>')
def get_device(address):
    with db_lock:
        dev = DB.get_one(address)
    if dev:
        return jsonify(dev)
    return jsonify({'error': 'Not found'}), 404


@app.route('/api/stats')
def get_stats():
    with db_lock:
        devs = DB.get_all()
    total = len(devs)
    now = datetime.now()
    active = sum(1 for d in devs if (now - datetime.fromisoformat(d['last_seen'])).total_seconds() < 30)
    brands = defaultdict(int)
    for d in devs:
        brands[d['manufacturer_name'] or 'Unknown'] += 1
    return jsonify({'total_devices': total, 'active_devices': active, 'brands': dict(brands), 'scanning': scanning_active})


@socketio.on('connect')
def handle_connect():
    print('✓ Client connected')
    emit('connected', {'status': 'connected'})


@socketio.on('disconnect')
def handle_disconnect():
    print('✗ Client disconnected')


@socketio.on('clear_devices')
def handle_clear():
    with db_lock:
        DB.clear()
    emit('devices_cleared', {}, broadcast=True)


@app.route('/calibrate')
def calibrate_page():
    return render_template('calibrate.html')


@app.route('/api/calibration/status')
def cal_status():
    return jsonify(calib_session.status())


@app.route('/api/calibration/current')
def cal_current():
    """Return the currently active calibration parameters."""
    import os
    from calibration import CALIBRATION_FILE
    if os.path.exists(CALIBRATION_FILE):
        with open(CALIBRATION_FILE) as f:
            return jsonify(json.load(f))
    return jsonify({'n': CAL_N, 'rssi_0': CAL_RSSI_0, 'saved': None})


@app.route('/api/calibration/start', methods=['POST'])
def cal_start():
    body = request.get_json() or {}
    addresses = body.get('addresses', [])
    steps     = body.get('steps', [1, 2, 3, 5, 8])
    if not addresses:
        return jsonify({'error': 'No devices selected'}), 400
    # Build name map from DB
    names = {}
    with db_lock:
        for addr in addresses:
            dev = DB.get_one(addr)
            if dev:
                names[addr] = dev.get('name') or addr
    calib_session.start(addresses, steps, names)
    return jsonify({'ok': True, 'status': calib_session.status()})


@app.route('/api/calibration/measure', methods=['POST'])
def cal_measure():
    """Start collecting RSSI for the current distance step."""
    body = request.get_json() or {}
    step_idx = body.get('step_idx')
    calib_session.begin_measurement(step_idx)
    socketio.emit('cal_measuring', {
        'step_idx':  calib_session.current_step_idx,
        'distance':  calib_session.steps[calib_session.current_step_idx],
        'duration':  MEASURE_DURATION,
    })
    # Background thread to emit progress ticks and completion
    def _watch():
        while not calib_session.step_complete():
            time.sleep(0.5)
            socketio.emit('cal_progress', {
                'seconds_remaining': calib_session.measurement_progress(),
                'step_counts': {
                    addr: len(calib_session.measurements[addr][calib_session.current_step_idx])
                    for addr in calib_session.devices
                },
            })
        socketio.emit('cal_step_done', {'step_idx': calib_session.current_step_idx})
    threading.Thread(target=_watch, daemon=True).start()
    return jsonify({'ok': True})


@app.route('/api/calibration/next', methods=['POST'])
def cal_next():
    more = calib_session.advance_step()
    return jsonify({'more': more, 'status': calib_session.status()})


@app.route('/api/calibration/fit', methods=['POST'])
def cal_fit():
    results = calib_session.compute_fit()
    return jsonify(results)


@app.route('/api/calibration/save', methods=['POST'])
def cal_save():
    global CAL_N, CAL_RSSI_0
    body = request.get_json() or {}
    n      = float(body.get('n',      calib_session.results['n']))
    rssi_0 = float(body.get('rssi_0', calib_session.results['rssi_0']))
    meta = {
        'n_devices': calib_session.results.get('n_devices_used', 0),
        'timestamp': datetime.now().isoformat(),
    }
    save_calibration(n, rssi_0, meta)
    CAL_N, CAL_RSSI_0 = n, rssi_0
    calib_session.stop()
    return jsonify({'ok': True, 'n': n, 'rssi_0': rssi_0})


@app.route('/api/calibration/reset', methods=['POST'])
def cal_reset():
    global CAL_N, CAL_RSSI_0
    import os
    from calibration import CALIBRATION_FILE, DEFAULT_N, DEFAULT_RSSI_0
    if os.path.exists(CALIBRATION_FILE):
        os.remove(CALIBRATION_FILE)
    CAL_N, CAL_RSSI_0 = DEFAULT_N, DEFAULT_RSSI_0
    return jsonify({'ok': True, 'n': CAL_N, 'rssi_0': CAL_RSSI_0})


if __name__ == '__main__':
    print("\n" + "="*50)
    print("BLE Scanner - Enhanced")
    print("="*50)

    init_database()
    migrate_database()
    print("✓ Database ready")

    scanner = Scanner()
    scanner.start()

    threading.Thread(target=cleanup_worker, daemon=True).start()
    print("✓ Cleanup worker started")

    print("\n✓ http://localhost:5001")
    print(f"✓ Expiry: Random={MAX_RANDOM_AGE}min, Normal={MAX_NORMAL_AGE}min\n")

    try:
        socketio.run(app, host='0.0.0.0', port=5001, debug=False, allow_unsafe_werkzeug=True)
    except KeyboardInterrupt:
        print("\nShutting down...")
        scanning_active = False