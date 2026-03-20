# service_uuids.py - Add this as a new file in your project

"""
Known BLE Service UUIDs for device identification.
Many devices (especially Google/Android devices) use service data instead of manufacturer data.
"""

SERVICE_UUIDS = {
    # Google Services
    0xFCF1: 'Google Fast Pair',
    0xFE2C: 'Google Nearby',
    0xFEAA: 'Google Eddystone',
    0xFD6F: 'Google Fast Pair',
    0xFE9F: 'Google Weave',
    0xFEA0: 'Google Chromecast',
    
    # Standard BLE Services
    0x180F: 'Battery Service',
    0x180A: 'Device Information',
    0x1812: 'Human Interface Device',
    0x180D: 'Heart Rate',
    0x1816: 'Cycling Speed and Cadence',
    0x1818: 'Cycling Power',
    0x181A: 'Environmental Sensing',
    0x181C: 'User Data',
    0x181D: 'Weight Scale',
    0x1826: 'Fitness Machine',
    
    # Xiaomi
    0xFFF0: 'Xiaomi',
    0xFE95: 'Xiaomi',
    0xFE9A: 'Xiaomi Scale',
    
    # Tile
    0xFFFD: 'Tile',
    0xFEED: 'Tile Tracker',
    
    # Fitbit
    0xFEBB: 'Fitbit',
    
    # Samsung
    0xFD5A: 'Samsung',
    
    # Exposure Notification (COVID tracking)
    0xFD6F: 'Exposure Notification',
    
    # Microsoft
    0xFDF0: 'Microsoft',
    
    # Philips Hue
    0xFE0F: 'Philips Hue',
    
    # Nordic UART Service
    0x6E400001: 'Nordic UART',
    
    # Estimote
    0xFE9A: 'Estimote',
}

# Service UUID prefixes for 128-bit UUIDs
SERVICE_UUID_PATTERNS = {
    'google': ['0000fe', '0000fc'],  # Google services often start with these
    'nordic': ['6e400001'],  # Nordic Semiconductor
}
