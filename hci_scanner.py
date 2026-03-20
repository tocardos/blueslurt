#!/usr/bin/env python3
"""
HCI Bluetooth Scanner - Enhanced
Improvements:
  1. local_name properly propagated from AD type 0x08/0x09
  2. Service UUID 0xFCF1 (Nearby Presence / Exposure Notification) decoded
  3. Raw BLE payload (hex + structured) stored for UI display
  4. All original bugs kept fixed
"""

import os
import sys
import struct
import time
import threading
import uuid
from datetime import datetime
from collections import deque
from device_apple import *

try:
    import bluetooth._bluetooth as bluez
    from bluetooth_utils import (
        toggle_device, enable_le_scan, disable_le_scan,
        parse_le_advertising_events, raw_packet_to_str
    )
    BLUETOOTH_UTILS_AVAILABLE = True
except ImportError:
    BLUETOOTH_UTILS_AVAILABLE = False
    print("Bluetooth utilities not available. Using mock data for demonstration.")


# Well-known 16-bit Service UUIDs
SERVICE_UUID_NAMES = {
    0x1800: "Generic Access",
    0x1801: "Generic Attribute",
    0x180A: "Device Information",
    0x180D: "Heart Rate",
    0x180F: "Battery Service",
    0x1810: "Blood Pressure",
    0x1816: "Cycling Speed and Cadence",
    0x1818: "Cycling Power",
    0x181A: "Environmental Sensing",
    0x1826: "Fitness Machine",
    0xFD5A: "DAIKIN BLE",
    0xFD6F: "COVID-19 Exposure Notification (Apple/Google)",
    0xFE9F: "Google (Fast Pair)",
    0xFEA0: "Google (Eddystone)",
    0xFEAA: "Google Eddystone",
    0xFEB0: "Philips Hue",
    0xFEC6: "KOKAM Co.",
    0xFECE: "Samsung (SmartThings)",
    0xFECF: "Samsung",
    0xFED8: "Google",
    0xFEF3: "Google",
    0xFEF4: "Google",
    0xFF00: "Manufacturer Specific (Custom)",
    0xFCF1: "Nearby Presence (Google Exposure / Matter)",
    0xFC58: "Apple (Continuity)",
    0xFD44: "Apple (FindMy accessory)",
    0x1523: "Nordic UART",
    0xFFE0: "HM-10 BLE Module",
    0xFFE1: "HM-10 BLE Module (RX/TX)",
    0x5261: "Ruuvi Tag Raw v1",
    0xFC58: "Apple Continuity",
}

# Google Nearby Presence / Matter / Exposure Notification frame types
NEARBY_FRAME_TYPES = {
    0x00: "Presence advertisement",
    0x01: "Fast Advertisement",
    0x02: "Extended Advertisement",
}


def decode_service_data(uuid16, data_bytes):
    """
    Return a human-readable dict describing a service data payload.
    """
    result = {
        'uuid': f"0x{uuid16:04X}",
        'uuid_name': SERVICE_UUID_NAMES.get(uuid16, f"Unknown (0x{uuid16:04X})"),
        'raw_hex': data_bytes.hex(),
        'decoded': {}
    }

    # --- Google Exposure Notification / Nearby Presence 0xFCF1 ---
    if uuid16 == 0xFCF1:
        if len(data_bytes) >= 1:
            frame_type = data_bytes[0]
            result['decoded']['frame_type'] = NEARBY_FRAME_TYPES.get(frame_type, f"0x{frame_type:02X}")
        if len(data_bytes) >= 2:
            result['decoded']['version'] = (data_bytes[1] >> 4) & 0x0F
            result['decoded']['tx_power_included'] = bool(data_bytes[1] & 0x08)
            result['decoded']['rfu'] = data_bytes[1] & 0x07
        if len(data_bytes) >= 3:
            result['decoded']['salt'] = data_bytes[2:].hex()

    # --- COVID Exposure Notification 0xFD6F ---
    elif uuid16 == 0xFD6F:
        if len(data_bytes) >= 16:
            result['decoded']['rpi'] = data_bytes[:16].hex()
        if len(data_bytes) >= 32:
            result['decoded']['aem'] = data_bytes[16:20].hex()

    # --- Google Eddystone 0xFEAA ---
    elif uuid16 == 0xFEAA:
        if len(data_bytes) >= 1:
            frame_type = data_bytes[0]
            frame_names = {0x00: 'UID', 0x10: 'URL', 0x20: 'TLM', 0x30: 'EID'}
            result['decoded']['frame_type'] = frame_names.get(frame_type, f"0x{frame_type:02X}")
            if frame_type == 0x10 and len(data_bytes) >= 3:  # URL
                url_schemes = {0x00: 'http://www.', 0x01: 'https://www.', 0x02: 'http://', 0x03: 'https://'}
                scheme = url_schemes.get(data_bytes[2], '')
                try:
                    url_body = data_bytes[3:].decode('ascii', errors='replace')
                    result['decoded']['url'] = scheme + url_body
                except Exception:
                    pass

    # --- Google Fast Pair 0xFE9F ---
    elif uuid16 == 0xFE9F:
        if len(data_bytes) >= 3:
            model_id = int.from_bytes(data_bytes[:3], 'big')
            result['decoded']['fast_pair_model_id'] = f"0x{model_id:06X}"

    # --- Battery 0x180F ---
    elif uuid16 == 0x180F and len(data_bytes) >= 1:
        result['decoded']['battery_percent'] = data_bytes[0]

    # --- Heart Rate 0x180D ---
    elif uuid16 == 0x180D and len(data_bytes) >= 2:
        flags = data_bytes[0]
        if flags & 0x01:
            bpm = struct.unpack_from('<H', data_bytes, 1)[0]
        else:
            bpm = data_bytes[1]
        result['decoded']['heart_rate_bpm'] = bpm

    return result


class HCIBluetoothScanner:
    def __init__(self, detection_callback=None, dev_id=0):
        self.dev_id = dev_id
        self.detection_callback = detection_callback
        self.scanning_active = False
        self.sock = None
        self.scan_thread = None

    def start_scanning(self):
        if not BLUETOOTH_UTILS_AVAILABLE:
            print("Bluetooth utilities not available. Cannot start scanning.")
            return
        if self.scanning_active:
            print("Scanning already active.")
            return
        self.scanning_active = True
        self.scan_thread = threading.Thread(target=self._scan_loop, daemon=True)
        self.scan_thread.start()

    def stop_scanning(self):
        self.scanning_active = False
        if self.sock:
            try:
                disable_le_scan(self.sock)
            except:
                pass

    def _scan_loop(self):
        try:
            toggle_device(self.dev_id, True)
            self.sock = bluez.hci_open_dev(self.dev_id)
            enable_le_scan(self.sock, filter_duplicates=False)
            parse_le_advertising_events(
                self.sock,
                handler=self._packet_handler,
                debug=False
            )
        except Exception as e:
            print(f"Error in scanning loop: {e}")
            import traceback
            traceback.print_exc()
        finally:
            if self.sock:
                try:
                    disable_le_scan(self.sock)
                except:
                    pass

    def _packet_handler(self, mac, adv_type, data, rssi):
        if not self.scanning_active:
            return
        data_str = raw_packet_to_str(data)
        print(f"\n{'='*60}")
        print(f"MAC: {mac}")
        print(f"RAW HEX: {data_str}")

        advertisement_data = MockAdvertisementData(mac, adv_type, data, rssi, data_str)
        device = MockDevice(mac)

        # Surface the local name onto the device object so app.py can use it
        if advertisement_data.local_name:
            device.name = advertisement_data.local_name

        if self.detection_callback:
            self.detection_callback(device, advertisement_data)

    def parse_apple_data(self, data_bytes):
        if not data_bytes or len(data_bytes) < 1:
            return None

        data_hex = data_bytes.hex()
        print(f"  PARSING APPLE DATA: {data_hex}")

        device_info = {
            'apple_type': None,
            'apple_additional_data': {}
        }

        parsed_tlv = self._parse_tlv(data_hex)
        print(f"  TLV keys found: {list(parsed_tlv.keys())}")

        if BLE_PACKET_TYPES.get('nearby') in parsed_tlv:
            nearby_data = parsed_tlv[BLE_PACKET_TYPES['nearby']]
            device_info['apple_type'] = 'Nearby'
            if len(nearby_data) >= 2:
                status_byte = nearby_data[0:2]
                device_info['apple_additional_data']['state'] = PHONE_STATES.get(
                    status_byte, f'Unknown({status_byte})')
                if len(nearby_data) >= 4:
                    device_info['apple_additional_data']['wifi'] = nearby_data[2:4]

        elif BLE_PACKET_TYPES.get('find_my') in parsed_tlv:
            device_info['apple_type'] = 'Find My'
            find_data = parsed_tlv[BLE_PACKET_TYPES['find_my']]
            if find_data:
                device_info['apple_additional_data']['payload'] = find_data

        elif BLE_PACKET_TYPES.get('airpods') in parsed_tlv:
            airpods_data = parsed_tlv[BLE_PACKET_TYPES['airpods']]
            if len(airpods_data) >= 6:
                model_hex = airpods_data[2:6]
                device_info['apple_type'] = PROXIMITY_DEV_MODELS.get(model_hex, 'AirPods')
                if len(airpods_data) >= 8:
                    state_hex = airpods_data[6:8]
                    device_info['apple_additional_data']['state'] = AIRPODS_STATES.get(
                        state_hex, f'Unknown({state_hex})')
                if len(airpods_data) >= 12:
                    battery1_hex = airpods_data[8:10]
                    try:
                        bat1 = int(battery1_hex, 16)
                        bat1_bin = f"{bat1:08b}"
                        device_info['apple_additional_data']['battery_left']  = int(bat1_bin[:4], 2) * 10
                        device_info['apple_additional_data']['battery_right'] = int(bat1_bin[4:], 2) * 10
                    except:
                        pass
                if len(airpods_data) >= 14:
                    color_hex = airpods_data[12:14]
                    device_info['apple_additional_data']['color'] = PROXIMITY_COLORS.get(
                        color_hex, f'Unknown({color_hex})')

        elif BLE_PACKET_TYPES.get('handoff') in parsed_tlv:
            device_info['apple_type'] = 'Handoff'
        elif BLE_PACKET_TYPES.get('airdrop') in parsed_tlv:
            device_info['apple_type'] = 'AirDrop'
        elif BLE_PACKET_TYPES.get('wifi_join') in parsed_tlv:
            device_info['apple_type'] = 'WiFi Join'
        elif BLE_PACKET_TYPES.get('hotspot') in parsed_tlv:
            device_info['apple_type'] = 'Hotspot'
        elif BLE_PACKET_TYPES.get('siri') in parsed_tlv:
            device_info['apple_type'] = 'Siri'
        elif BLE_PACKET_TYPES.get('homekit') in parsed_tlv:
            device_info['apple_type'] = 'HomeKit'
        elif BLE_PACKET_TYPES.get('watch_c') in parsed_tlv:
            device_info['apple_type'] = 'Apple Watch'
        elif BLE_PACKET_TYPES.get('airplay') in parsed_tlv:
            device_info['apple_type'] = 'AirPlay'
        elif BLE_PACKET_TYPES.get('airprint') in parsed_tlv:
            device_info['apple_type'] = 'AirPrint'
        elif BLE_PACKET_TYPES.get('wifi_set') in parsed_tlv:
            device_info['apple_type'] = 'WiFi Settings'

        if not device_info['apple_type'] and parsed_tlv:
            device_info['apple_type'] = f"Apple (type=0x{list(parsed_tlv.keys())[0]})"
            device_info['apple_additional_data']['raw_tlv'] = str(parsed_tlv)

        return device_info if (device_info['apple_type'] or device_info['apple_additional_data']) else None

    def _parse_tlv(self, data_hex):
        parsed_data = {}
        i = 0
        while i + 4 <= len(data_hex):
            tag = data_hex[i:i+2]
            length_hex = data_hex[i+2:i+4]
            try:
                val_len = int(length_hex, 16)
            except ValueError:
                break
            value_start = i + 4
            value_end = value_start + val_len * 2
            if value_end > len(data_hex):
                break
            parsed_data[tag] = data_hex[value_start:value_end]
            i = value_end
        return parsed_data


class MockDevice:
    def __init__(self, address, name=None):
        self.address = address
        self.name = name


class MockAdvertisementData:
    def __init__(self, mac, adv_type, data, rssi, data_hex=None):
        self.mac = mac
        self.adv_type = adv_type
        self.data = data
        self.rssi = rssi
        self.data_hex = data_hex or (data.hex() if data else '')
        self.manufacturer_data = {}
        self.service_data = {}
        self.service_uuids = []
        self.local_name = None
        self.tx_power = None

        # Apple-specific fields
        self.apple_type = None
        self.apple_device_type = None
        self.apple_additional_data = {}

        # Decoded service data entries (list of dicts from decode_service_data)
        self.decoded_service_data = []

        # Structured AD records for raw payload display
        self.ad_records = []

        # Raw payload hex (full)
        self.raw_payload_hex = self.data_hex

        self._scanner_ref = HCIBluetoothScanner()
        self._parse_full_packet()

    def _parse_full_packet(self):
        if not self.data_hex:
            return

        self._parse_ad_structures()

        if APPLE_COMPANY_ID in self.manufacturer_data:
            apple_bytes = self.manufacturer_data[APPLE_COMPANY_ID]
            result = self._scanner_ref.parse_apple_data(apple_bytes)
            if result:
                self.apple_type = result.get('apple_type')
                self.apple_additional_data = result.get('apple_additional_data', {})

        if APPLE_COMPANY_ID_HEX in self.data_hex:
            apple_idx = self.data_hex.find(APPLE_COMPANY_ID_HEX)
            header = self.data_hex[:apple_idx]
            for sig, device_name in APPLE_DEVICE_SIGNATURES.items():
                if sig in header:
                    self.apple_device_type = device_name
                    break

    def _parse_ad_structures(self):
        if not self.data or len(self.data) == 0:
            return

        AD_TYPE_NAMES = {
            0x01: "Flags",
            0x02: "Incomplete 16-bit UUIDs",
            0x03: "Complete 16-bit UUIDs",
            0x04: "Incomplete 32-bit UUIDs",
            0x05: "Complete 32-bit UUIDs",
            0x06: "Incomplete 128-bit UUIDs",
            0x07: "Complete 128-bit UUIDs",
            0x08: "Shortened Local Name",
            0x09: "Complete Local Name",
            0x0A: "TX Power Level",
            0x0D: "Class of Device",
            0x16: "Service Data (16-bit UUID)",
            0x20: "Service Data (32-bit UUID)",
            0x21: "Service Data (128-bit UUID)",
            0xFF: "Manufacturer Specific Data",
            0x2B: "Mesh Beacon",
        }

        FLAGS_MAP = {
            0: "LE Limited Discoverable",
            1: "LE General Discoverable",
            2: "BR/EDR Not Supported",
            3: "Simultaneous LE+BR/EDR (Controller)",
            4: "Simultaneous LE+BR/EDR (Host)",
        }

        i = 0
        while i < len(self.data):
            length = self.data[i]
            if length == 0:
                break
            if i + length >= len(self.data):
                break

            ad_type = self.data[i + 1]
            ad_data = self.data[i + 2: i + 1 + length]
            ad_hex = ad_data.hex()

            type_name = AD_TYPE_NAMES.get(ad_type, f"Unknown (0x{ad_type:02X})")
            record = {
                'type': f"0x{ad_type:02X}",
                'type_name': type_name,
                'length': length - 1,
                'raw_hex': ad_hex,
                'decoded': {}
            }

            # Manufacturer Specific Data (0xFF)
            if ad_type == 0xFF and len(ad_data) >= 2:
                company_id = struct.unpack('<H', ad_data[0:2])[0]
                mfg_payload = ad_data[2:]
                self.manufacturer_data[company_id] = mfg_payload
                record['decoded']['company_id'] = f"0x{company_id:04X}"
                record['decoded']['payload_hex'] = mfg_payload.hex()

            # TX Power Level (0x0A)
            elif ad_type == 0x0A and len(ad_data) >= 1:
                self.tx_power = struct.unpack('b', bytes([ad_data[0]]))[0]
                record['decoded']['tx_power_dbm'] = self.tx_power

            # Local Name (0x08 shortened, 0x09 complete)
            elif ad_type in [0x08, 0x09]:
                try:
                    self.local_name = ad_data.decode('utf-8', errors='replace')
                    record['decoded']['name'] = self.local_name
                    print(f"  LOCAL NAME ({type_name}): {self.local_name}")
                except Exception:
                    pass

            # Flags (0x01)
            elif ad_type == 0x01 and len(ad_data) >= 1:
                flags_val = ad_data[0]
                active_flags = [FLAGS_MAP[b] for b in range(5) if flags_val & (1 << b)]
                record['decoded']['flags_byte'] = f"0x{flags_val:02X}"
                record['decoded']['flags'] = active_flags

            # Service Data — 16-bit UUID (0x16)
            elif ad_type == 0x16 and len(ad_data) >= 2:
                service_uuid = struct.unpack('<H', ad_data[0:2])[0]
                payload_bytes = ad_data[2:]
                self.service_data[service_uuid] = payload_bytes
                uuid_name = SERVICE_UUID_NAMES.get(service_uuid, f"Unknown (0x{service_uuid:04X})")
                decoded = decode_service_data(service_uuid, payload_bytes)
                self.decoded_service_data.append(decoded)
                record['decoded']['uuid'] = f"0x{service_uuid:04X}"
                record['decoded']['uuid_name'] = uuid_name
                record['decoded']['payload_hex'] = payload_bytes.hex()
                record['decoded']['service_decoded'] = decoded.get('decoded', {})
                print(f"  SERVICE DATA: UUID=0x{service_uuid:04X} ({uuid_name}) data={payload_bytes.hex()}")

            # 16-bit Service UUID lists
            elif ad_type in [0x02, 0x03] and len(ad_data) >= 2:
                if len(ad_data) % 2 == 0:
                    uuids = []
                    for j in range(0, len(ad_data), 2):
                        u = struct.unpack('<H', ad_data[j:j+2])[0]
                        self.service_uuids.append(u)
                        uuids.append(f"0x{u:04X} ({SERVICE_UUID_NAMES.get(u, 'Unknown')})")
                    record['decoded']['uuids'] = uuids

            # 128-bit Service UUID lists
            elif ad_type in [0x06, 0x07] and len(ad_data) >= 16:
                if len(ad_data) % 16 == 0:
                    uuids = []
                    for j in range(0, len(ad_data), 16):
                        try:
                            u = str(uuid.UUID(bytes=bytes(ad_data[j:j+16])))
                            self.service_uuids.append(u)
                            uuids.append(u)
                        except:
                            pass
                    record['decoded']['uuids'] = uuids

            # Mesh Beacon (0x2B)
            elif ad_type == 0x2B:
                self.mesh_beacon = True
                if len(ad_data) > 0:
                    btype = ad_data[0]
                    labels = {0x00: 'Network ID', 0x01: 'Secure Network Beacon'}
                    record['decoded']['beacon_type'] = labels.get(btype, f"0x{btype:02X}")

            self.ad_records.append(record)
            i += 1 + length