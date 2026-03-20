// BLE Scanner - Complete Upgraded Frontend
// Integrates: live detail panel via socket, raw BLE payload AD records,
// decoded service data, correct name display, Apple info, service UUID names

let devices = new Map();
let selectedDevice = null;
let currentSort = 'rssi';
let currentBrandSort = 'rssi';
let currentView = 'list';
let searchQuery = '';
let rssiChart = null;
let lastUpdateTime = 0;
let detailsRefreshInterval = null;
const UPDATE_THROTTLE = 500;

const socket = io();

// ── Well-known 16-bit Service UUID names (mirrors backend) ─────────────────
const SERVICE_UUID_NAMES = {
    '0x1800': 'Generic Access',       '0x1801': 'Generic Attribute',
    '0x180a': 'Device Information',   '0x180d': 'Heart Rate',
    '0x180f': 'Battery Service',      '0x1810': 'Blood Pressure',
    '0x1816': 'Cycling Speed/Cadence','0x1818': 'Cycling Power',
    '0x181a': 'Environmental Sensing','0x1826': 'Fitness Machine',
    '0xfd5a': 'DAIKIN BLE',           '0xfd6f': 'COVID-19 Exposure Notification',
    '0xfe9f': 'Google Fast Pair',     '0xfeaa': 'Google Eddystone',
    '0xfeb0': 'Philips Hue',          '0xfece': 'Samsung SmartThings',
    '0xfed8': 'Google',               '0xff00': 'Manufacturer Specific',
    '0xfcf1': 'Nearby Presence (Google/Matter)',
    '0xfc58': 'Apple Continuity',     '0xfd44': 'Apple FindMy Accessory',
    '0xffe0': 'HM-10 BLE',            '0xffe1': 'HM-10 BLE (RX/TX)',
};

function lookupUUID(uuid) {
    const key = String(uuid).toLowerCase();
    // Short 16-bit form like "fcf1" or "0xfcf1"
    const normalized = key.startsWith('0x') ? key : `0x${key}`;
    return SERVICE_UUID_NAMES[normalized] || SERVICE_UUID_NAMES[key] || null;
}

// ── Init ───────────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
    initializeEventListeners();
    initializeSocket();
    loadDevices();
});

function initializeSocket() {
    socket.on('connect', () => {
        console.log('Connected');
        updateScanStatus(true);
    });

    socket.on('disconnect', () => {
        console.log('Disconnected');
        updateScanStatus(false);
    });

    // Live per-packet update — patch Map + single row only, never re-render brands
    socket.on('device_updated', (update) => {
        const existing = devices.get(update.address);
        if (existing) {
            existing.rssi = update.rssi;
            existing.estimated_distance = update.estimated_distance;
            existing.last_seen = update.last_seen;
            if (update.name && update.name !== 'BLE Device' && update.name !== 'Random BLE Device') {
                existing.name = update.name;
            }
            devices.set(update.address, existing);
            if (currentView === 'list') updateListRowInPlace(update.address);
            if (selectedDevice && selectedDevice.address === update.address) {
                patchDetailPanel(update);
            }
        }
    });

    socket.on('devices_cleaned', (data) => {
        console.log('Devices cleaned:', data.deleted);
        loadDevices();
    });

    socket.on('devices_cleared', () => {
        devices.clear();
        renderDeviceList();
        closeDetails();
    });
}

function initializeEventListeners() {
    document.getElementById('start-scan').addEventListener('click', () => socket.emit('start_scan'));
    document.getElementById('stop-scan').addEventListener('click',  () => socket.emit('stop_scan'));
    document.getElementById('clear-devices').addEventListener('click', () => {
        if (confirm('Clear all devices?')) socket.emit('clear_devices');
    });

    document.querySelectorAll('.btn-sort').forEach(btn => {
        btn.addEventListener('click', (e) => {
            document.querySelectorAll('.btn-sort').forEach(b => b.classList.remove('active'));
            e.currentTarget.classList.add('active');
            currentSort = e.currentTarget.dataset.sort;
            renderDeviceList();
        });
    });

    document.querySelectorAll('.btn-view').forEach(btn => {
        btn.addEventListener('click', (e) => {
            document.querySelectorAll('.btn-view').forEach(b => b.classList.remove('active'));
            e.currentTarget.classList.add('active');
            currentView = e.currentTarget.dataset.view;
            switchView(currentView);
        });
    });

    document.getElementById('search-input').addEventListener('input', (e) => {
        searchQuery = e.target.value.toLowerCase();
        renderDeviceList();
    });

    document.getElementById('close-details').addEventListener('click', closeDetails);

    // Auto-refresh every 4 s
    setInterval(loadDevices, 2000);

    // Brands sort buttons
    document.querySelectorAll('.btn-brand-sort').forEach(btn => {
        btn.addEventListener('click', (e) => {
            document.querySelectorAll('.btn-brand-sort').forEach(b => b.classList.remove('active'));
            e.currentTarget.classList.add('active');
            currentBrandSort = e.currentTarget.dataset.sort;
            renderBrandsView();
        });
    });
}

// ── Data loading ───────────────────────────────────────────────────────────
async function loadDevices() {
    const now = Date.now();
    if (now - lastUpdateTime < UPDATE_THROTTLE) return;
    lastUpdateTime = now;

    try {
        const response = await fetch('/api/devices');
        const data = await response.json();

        // Remove stale entries
        const incoming = new Set(data.devices.map(d => d.address));
        for (const [addr] of devices.entries()) {
            if (!incoming.has(addr)) devices.delete(addr);
        }
        data.devices.forEach(d => devices.set(d.address, d));

        document.getElementById('active-count').textContent = data.devices.filter(d =>
            (Date.now() - new Date(d.last_seen).getTime()) < 30000).length;
        document.getElementById('total-count').textContent = data.count;

        if (currentView === 'list')        renderDeviceList();
        else if (currentView === 'brands') renderBrandsView();

        // If selected device is still alive, refresh its data quietly
        if (selectedDevice) {
            const fresh = devices.get(selectedDevice.address);
            if (fresh) {
                selectedDevice = fresh;
                patchDetailPanel({
                    address:            fresh.address,
                    rssi:               fresh.rssi,
                    estimated_distance: fresh.estimated_distance,
                    last_seen:          fresh.last_seen,
                    beacon_count:       fresh.beacon_count,
                    rssi_history:       fresh.rssi_history,
                });
            }
        }
    } catch (e) {
        console.error('Error loading devices:', e);
    }
}

// ── List rendering ─────────────────────────────────────────────────────────
function renderDeviceList() {
    const tbody = document.getElementById('device-list');
    let list = Array.from(devices.values());

    if (searchQuery) {
        list = list.filter(d =>
            d.address.toLowerCase().includes(searchQuery) ||
            (d.name  || '').toLowerCase().includes(searchQuery) ||
            (d.manufacturer_name  || '').toLowerCase().includes(searchQuery) ||
            (d.apple_packet_type  || '').toLowerCase().includes(searchQuery) ||
            (d.apple_type         || '').toLowerCase().includes(searchQuery)
        );
    }

    list.sort((a, b) => {
        switch (currentSort) {
            case 'rssi':  return (b.rssi || -100) - (a.rssi || -100);
            case 'time':  return new Date(b.last_seen) - new Date(a.last_seen);
            case 'brand': return (a.manufacturer_name || 'Unknown').toLowerCase()
                               .localeCompare((b.manufacturer_name || 'Unknown').toLowerCase());
            case 'name':  return (a.name || '').localeCompare(b.name || '');
            default:      return 0;
        }
    });

    if (!list.length) {
        tbody.innerHTML = `<tr class="no-devices"><td colspan="6">
            <div class="empty-state">
                <span class="empty-icon">🔍</span>
                <p>No devices found</p>
            </div></td></tr>`;
        return;
    }

    const frag = document.createDocumentFragment();
    list.forEach(d => {
        const tr = document.createElement('tr');
        tr.dataset.address = d.address;
        tr.className = (selectedDevice && selectedDevice.address === d.address) ? 'selected' : '';
        tr.onclick = () => selectDevice(d.address);
        tr.innerHTML = buildListRow(d);
        frag.appendChild(tr);
    });
    tbody.innerHTML = '';
    tbody.appendChild(frag);
}

function buildListRow(d) {
    const appleTag = appleTypeBadge(d);
    const timeClass = stalenessClass(d.last_seen);
    // Show real name if present (from BLE advertisement name field)
    const displayName = d.name && !['BLE Device','Random BLE Device'].includes(d.name)
        ? `<strong>${escapeHtml(d.name)}</strong>`
        : `<span style="opacity:.5">${escapeHtml(d.name || 'Unknown')}</span>`;

    return `
        <td>
            <div class="device-name">
                <span>${displayName}</span>
                <span class="device-mac">${d.address}</span>
                ${appleTag}
            </div>
        </td>
        <td>${escapeHtml(d.manufacturer_name || 'Unknown')}</td>
        <td><span class="rssi-badge ${getRssiClass(d.rssi)}">${d.rssi} dBm</span></td>
        <td><span class="distance-badge">${d.estimated_distance ? formatDistance(d.estimated_distance) : 'N/A'}</span></td>
        <td><span class="time-ago ${timeClass}">${getTimeAgo(d.last_seen)}</span></td>
        <td><span class="packet-count">${d.beacon_count}</span></td>`;
}

// Update a single row without redrawing the full table
function updateListRowInPlace(address) {
    const d = devices.get(address);
    if (!d) return;
    const tr = document.querySelector(`tr[data-address="${address}"]`);
    if (tr) tr.innerHTML = buildListRow(d);
}

// ── Device selection ───────────────────────────────────────────────────────
async function selectDevice(address) {
    try {
        const response = await fetch(`/api/device/${address}`);
        const device   = await response.json();
        if (device.error) return;
        selectedDevice = device;
        devices.set(address, device); // merge full data back

        document.querySelectorAll('.device-table tbody tr').forEach(tr =>
            tr.classList.toggle('selected', tr.dataset.address === address));

        document.querySelectorAll('.brand-device-row').forEach(el =>
            el.classList.toggle('selected', el.dataset.address === address));

        showDeviceDetails(device);
    } catch (e) {
        console.error('Error loading device:', e);
    }
}

window.selectDeviceStayInView = function(address) { selectDevice(address); };

// ── Detail panel — full render ─────────────────────────────────────────────
function showDeviceDetails(device) {
    document.getElementById('details-title').textContent = device.name || device.address;
    const content = document.getElementById('details-content');

    // Apple banner
    let appleSection = '';
    if (device.apple_packet_type || device.apple_type) {
        const label = device.apple_packet_type || device.apple_type;
        const sub   = device.apple_device_type
            ? `<span class="apple-sub"> · ${escapeHtml(device.apple_device_type)}</span>` : '';
        appleSection = `
        <div class="detail-section apple-banner">
            <div class="apple-banner-inner">
                <span class="apple-icon">🍎</span>
                <div>
                    <div class="apple-label">${escapeHtml(label)}${sub}</div>
                    ${device.apple_type && device.apple_packet_type
                        ? `<div class="apple-sublabel">Raw type: ${escapeHtml(device.apple_type)}</div>` : ''}
                </div>
            </div>
        </div>`;
    }

    let html = appleSection + `
        <div class="detail-section">
            <h3>Device Information</h3>
            <div class="detail-grid">
                <div class="detail-item">
                    <span class="detail-label">Name</span>
                    <span class="detail-value name-value">${escapeHtml(device.name || '—')}</span>
                </div>
                <div class="detail-item">
                    <span class="detail-label">MAC Address</span>
                    <span class="detail-value mono-value">${device.address}</span>
                </div>
                <div class="detail-item">
                    <span class="detail-label">Address Type</span>
                    <span class="detail-value">${device.is_random_address ? '🎲 Random' : '🏷 Public'}</span>
                </div>
                <div class="detail-item">
                    <span class="detail-label">Manufacturer</span>
                    <span class="detail-value">${escapeHtml(device.manufacturer_name || '—')}</span>
                </div>
                <div class="detail-item">
                    <span class="detail-label">First Seen</span>
                    <span class="detail-value">${formatDateTime(device.first_seen)}</span>
                </div>
                <div class="detail-item">
                    <span class="detail-label">Last Seen</span>
                    <span id="live-last-seen" class="detail-value time-ago ${stalenessClass(device.last_seen)}">${getTimeAgo(device.last_seen)}</span>
                </div>
                <div class="detail-item">
                    <span class="detail-label">Beacon Count</span>
                    <span id="live-beacon-count" class="detail-value">${device.beacon_count}</span>
                </div>
            </div>
        </div>

        <div class="detail-section">
            <h3>Signal</h3>
            <div class="detail-grid">
                <div class="detail-item">
                    <span class="detail-label">RSSI</span>
                    <span id="live-rssi" class="detail-value ${getRssiClass(device.rssi)}">${device.rssi} dBm</span>
                </div>
                <div class="detail-item">
                    <span class="detail-label">TX Power</span>
                    <span class="detail-value">${device.tx_power != null ? device.tx_power + ' dBm' : '—'}</span>
                </div>
                <div class="detail-item">
                    <span class="detail-label">Est. Distance</span>
                    <span id="live-distance" class="detail-value">${device.estimated_distance ? formatDistance(device.estimated_distance) : '—'}</span>
                </div>
            </div>
        </div>`;

    // Apple extra data
    if (device.apple_data && Object.keys(device.apple_data).length) {
        html += `
        <div class="detail-section">
            <h3>Apple Payload</h3>
            <div class="detail-grid">
            ${Object.entries(device.apple_data).map(([k, v]) => `
                <div class="detail-item">
                    <span class="detail-label">${escapeHtml(k)}</span>
                    <span class="detail-value mono-value">${escapeHtml(String(v))}</span>
                </div>`).join('')}
            </div>
        </div>`;
    }

    // Decoded service data — new section
    if (device.decoded_service_data && device.decoded_service_data.length) {
        html += `
        <div class="detail-section">
            <h3>Service Data</h3>
            ${device.decoded_service_data.map(svc => buildDecodedServiceCard(svc)).join('')}
        </div>`;
    }

    // Service UUID list (with name lookup)
    if (device.service_uuids && device.service_uuids.length) {
        html += `
        <div class="detail-section">
            <h3>Service UUIDs</h3>
            <div class="detail-grid">
            ${device.service_uuids.map(u => {
                const name = lookupUUID(u);
                return `
                <div class="detail-item">
                    <span class="detail-label mono-value">${escapeHtml(String(u))}</span>
                    <span class="detail-value">${name ? escapeHtml(name) : '<span style="opacity:.4">Unknown</span>'}</span>
                </div>`;
            }).join('')}
            </div>
        </div>`;
    }

    // RSSI chart
    html += `
        <div class="detail-section">
            <h3>RSSI History <span id="rssi-chart-title" class="chart-subtitle">(${(device.rssi_history||[]).length} readings)</span></h3>
            <div class="rssi-chart-container">
                <canvas id="rssi-chart"></canvas>
            </div>
        </div>`;

    // BLE Payload — raw + structured AD records
    html += buildPayloadSection(device);

    content.innerHTML = html;
    createRssiChart(device.rssi_history || []);
    wirePayloadToggles();
}

// ── Detail panel — live patch (no full redraw) ─────────────────────────────
function patchDetailPanel(update) {
    const rssiEl = document.getElementById('live-rssi');
    if (rssiEl) {
        rssiEl.textContent = `${update.rssi} dBm`;
        rssiEl.className = `detail-value ${getRssiClass(update.rssi)}`;
    }
    const distEl = document.getElementById('live-distance');
    if (distEl) distEl.textContent = update.estimated_distance ? formatDistance(update.estimated_distance) : '—';

    const lsEl = document.getElementById('live-last-seen');
    if (lsEl) {
        lsEl.textContent = getTimeAgo(update.last_seen);
        lsEl.className   = `detail-value time-ago ${stalenessClass(update.last_seen)}`;
    }
    const bcEl = document.getElementById('live-beacon-count');
    if (bcEl && update.beacon_count != null) bcEl.textContent = update.beacon_count;

    // Extend chart
    if (rssiChart && update.rssi != null) {
        const labels = rssiChart.data.labels;
        const values = rssiChart.data.datasets[0].data;

        // If we got a full history array, sync it; otherwise append one point
        if (update.rssi_history && update.rssi_history.length > labels.length) {
            const h = update.rssi_history;
            rssiChart.data.labels   = h.map((_, i) => i + 1);
            rssiChart.data.datasets[0].data = h.map(p => p.rssi);
        } else {
            labels.push(labels.length + 1);
            values.push(update.rssi);
            if (labels.length > 80) { labels.shift(); values.shift(); }
        }
        rssiChart.update('none');

        const title = document.getElementById('rssi-chart-title');
        if (title) title.textContent = `(${rssiChart.data.labels.length} readings)`;
    }
}

// ── Decoded service data card ──────────────────────────────────────────────
function buildDecodedServiceCard(svc) {
    const decoded = svc.decoded || {};
    const hasDecoded = Object.keys(decoded).length > 0;
    return `
    <div class="svc-card">
        <div class="svc-card-header">
            <span class="svc-uuid">${escapeHtml(svc.uuid)}</span>
            <span class="svc-name">${escapeHtml(svc.uuid_name || 'Unknown')}</span>
        </div>
        <div class="detail-grid" style="padding:8px 0 0">
            <div class="detail-item">
                <span class="detail-label">Raw</span>
                <span class="detail-value mono-value payload-bytes">${escapeHtml(svc.raw_hex)}</span>
            </div>
            ${hasDecoded ? Object.entries(decoded).map(([k, v]) => `
            <div class="detail-item">
                <span class="detail-label">${escapeHtml(k)}</span>
                <span class="detail-value decoded-value">${escapeHtml(String(v))}</span>
            </div>`).join('') : ''}
        </div>
    </div>`;
}

// ── BLE Payload section ────────────────────────────────────────────────────
function buildPayloadSection(device) {
    const hasRaw = device.raw_payload_hex;
    const hasAD  = device.ad_records && device.ad_records.length;
    if (!hasRaw && !hasAD) return '';

    let adHtml = '';
    if (hasAD) {
        adHtml = device.ad_records.map((rec, i) => buildAdRecord(rec, i)).join('');
    }

    const rawFormatted = hasRaw ? formatHexSpaced(device.raw_payload_hex) : '';

    return `
    <div class="detail-section payload-section">
        <h3 class="payload-heading">
            BLE Payload
            <button class="payload-toggle-btn" data-target="payload-body">▶ Expand</button>
        </h3>
        <div id="payload-body" class="payload-body" style="display:none">
            ${hasRaw ? `
            <div class="payload-raw-block">
                <div class="payload-raw-label">Raw hex (${device.raw_payload_hex.length/2} bytes)</div>
                <div class="payload-raw">${rawFormatted}</div>
            </div>` : ''}
            ${hasAD ? `<div class="ad-records">${adHtml}</div>` : ''}
        </div>
    </div>`;
}

function buildAdRecord(rec, index) {
    const decoded = rec.decoded || {};
    const hasDecoded = Object.keys(decoded).length > 0;
    const id = `ad-body-${index}`;

    const typeColors = {
        '0x01':'#64748b','0x08':'#22c55e','0x09':'#22c55e',
        '0x0a':'#94a3b8','0xff':'#f59e0b','0x16':'#a78bfa',
        '0x02':'#7c3aed','0x03':'#7c3aed','0x06':'#7c3aed','0x07':'#7c3aed',
    };
    const col = typeColors[rec.type.toLowerCase()] || '#4f8ef7';

    let decodedRows = '';
    if (hasDecoded) {
        decodedRows = Object.entries(decoded).map(([k, v]) => {
            let display = '';
            if (k === 'name') {
                display = `<span class="ad-name-value">${escapeHtml(String(v))}</span>`;
            } else if (k === 'flags' && Array.isArray(v)) {
                display = `<span class="mono-value">${v.map(f => escapeHtml(String(f))).join(', ')}</span>`;
            } else if (k === 'service_decoded' && typeof v === 'object') {
                display = Object.entries(v).map(([sk, sv]) =>
                    `<span class="decoded-kv"><em>${escapeHtml(sk)}</em> ${escapeHtml(String(sv))}</span>`
                ).join(' ');
            } else if (k === 'uuids' && Array.isArray(v)) {
                display = v.map(u => `<div class="mono-value uuid-entry">${escapeHtml(String(u))}</div>`).join('');
            } else {
                display = `<span class="mono-value">${escapeHtml(String(v))}</span>`;
            }
            return `<div class="ad-decoded-row">
                <span class="ad-decoded-key">${escapeHtml(k)}</span>
                <span class="ad-decoded-val">${display}</span>
            </div>`;
        }).join('');
    }

    return `
    <div class="ad-record">
        <div class="ad-record-header" data-target="${id}">
            <span class="ad-type-pill" style="background:${col}22;color:${col};border-color:${col}44">${escapeHtml(rec.type)}</span>
            <span class="ad-type-name">${escapeHtml(rec.type_name)}</span>
            <span class="ad-len">${rec.length} B</span>
            <span class="ad-chevron">▶</span>
        </div>
        <div id="${id}" class="ad-record-body" style="display:none">
            <div class="payload-bytes">${escapeHtml(rec.raw_hex)}</div>
            ${decodedRows}
        </div>
    </div>`;
}

function wirePayloadToggles() {
    // Main payload toggle
    document.querySelectorAll('.payload-toggle-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            const target = document.getElementById(btn.dataset.target);
            if (!target) return;
            const open = target.style.display !== 'none';
            target.style.display = open ? 'none' : 'block';
            btn.textContent = open ? '▶ Expand' : '▼ Collapse';
        });
    });

    // AD record toggles
    document.querySelectorAll('.ad-record-header').forEach(hdr => {
        hdr.addEventListener('click', () => {
            const body  = document.getElementById(hdr.dataset.target);
            const chev  = hdr.querySelector('.ad-chevron');
            if (!body) return;
            const open  = body.style.display !== 'none';
            body.style.display = open ? 'none' : 'block';
            if (chev) chev.textContent = open ? '▶' : '▼';
            hdr.classList.toggle('open', !open);
        });
    });
}

// ── RSSI Chart ─────────────────────────────────────────────────────────────
function createRssiChart(history) {
    const ctx = document.getElementById('rssi-chart');
    if (!ctx) return;
    if (rssiChart) { rssiChart.destroy(); rssiChart = null; }
    if (!history.length) return;

    const h = history.slice(-80);
    rssiChart = new Chart(ctx, {
        type: 'line',
        data: {
            labels: h.map((_, i) => i + 1),
            datasets: [{
                label: 'RSSI (dBm)',
                data: h.map(p => p.rssi),
                borderColor: '#00d4ff',
                backgroundColor: 'rgba(0,212,255,0.08)',
                tension: 0.35,
                fill: true,
                pointRadius: 0,
                borderWidth: 1.5,
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            animation: false,
            plugins: { legend: { display: false } },
            scales: {
                y: { beginAtZero: false, min: -100, max: -20,
                     grid: { color: '#2d3748' }, ticks: { color: '#94a3b8' } },
                x: { grid: { color: '#2d3748' }, ticks: { color: '#94a3b8', maxTicksLimit: 8 } }
            }
        }
    });
}

// ── Close details ──────────────────────────────────────────────────────────
function closeDetails() {
    selectedDevice = null;
    if (detailsRefreshInterval) { clearInterval(detailsRefreshInterval); detailsRefreshInterval = null; }
    document.getElementById('details-content').innerHTML = '<p class="details-placeholder">Select a device to view details</p>';
    document.getElementById('details-title').textContent = 'Device Details';
    document.querySelectorAll('.device-table tbody tr').forEach(tr => tr.classList.remove('selected'));
    if (rssiChart) { rssiChart.destroy(); rssiChart = null; }
}

// ── Views ──────────────────────────────────────────────────────────────────
function switchView(view) {
    document.querySelectorAll('.view-panel').forEach(p => p.classList.remove('active'));
    document.getElementById(`${view}-view`).classList.add('active');
    if (view === 'brands') renderBrandsView();
    else if (view === 'list') renderDeviceList();
}

function renderBrandsView() {
    const container = document.getElementById('brands-container');
    const brands = {};
    devices.forEach(d => {
        const brand = d.manufacturer_name || 'Unknown';
        if (!brands[brand]) brands[brand] = [];
        brands[brand].push(d);
    });

    const sortFn = currentBrandSort === 'rssi'
        ? (a, b) => (b.rssi || -100) - (a.rssi || -100)
        : (a, b) => new Date(b.last_seen) - new Date(a.last_seen);

    const html = Object.entries(brands)
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([brand, devs]) => {
            const sorted = [...devs].sort(sortFn);
            return `
            <div class="brand-group">
                <div class="brand-header">
                    <span>${escapeHtml(brand)}</span>
                    <span>${devs.length} device${devs.length !== 1 ? 's' : ''}</span>
                </div>
                <div class="brand-devices">
                    ${sorted.map(d => {
                        const tc = stalenessClass(d.last_seen);
                        const appleTag = appleTypeBadge(d);
                        const displayName = d.name && !['BLE Device','Random BLE Device'].includes(d.name)
                            ? `<strong>${escapeHtml(d.name)}</strong>`
                            : `<span style="opacity:.45">${escapeHtml(d.name||'Unknown')}</span>`;
                        const isSelected = selectedDevice && selectedDevice.address === d.address;
                        return `
                        <div class="detail-item brand-device-row${isSelected ? ' selected' : ''}"
                             data-address="${d.address}"
                             onclick="selectDeviceStayInView('${d.address}')">
                            <div style="flex:1;min-width:0">
                                <div class="device-name">
                                    <span>${displayName}</span>
                                    <span class="device-mac">${d.address}</span>
                                </div>
                                ${appleTag}
                            </div>
                            <div class="brand-device-right">
                                <span class="rssi-badge ${getRssiClass(d.rssi)}">${d.rssi} dBm</span>
                                <span class="time-ago ${tc}" style="font-size:.75em">${getTimeAgo(d.last_seen)}</span>
                            </div>
                        </div>`;
                    }).join('')}
                </div>
            </div>`;
        }).join('');

    container.innerHTML = html || '<p style="opacity:.45;text-align:center;padding:2rem">No devices</p>';
}

// ── Scan status ────────────────────────────────────────────────────────────
function updateScanStatus(scanning) {
    const dot  = document.getElementById('scan-status');
    const text = document.getElementById('scan-text');
    dot.style.background  = scanning ? 'var(--accent-green)' : 'var(--accent-red)';
    text.textContent = scanning ? 'Scanning' : 'Stopped';
}

// ── Badge helpers ──────────────────────────────────────────────────────────
function appleTypeBadge(device) {
    const type = device.apple_packet_type || device.apple_type;
    if (!type) return '';
    return `<span class="apple-type-badge" title="${escapeHtml(type)}">🍎 ${escapeHtml(type)}</span>`;
}

function stalenessClass(lastSeen) {
    const age = (Date.now() - new Date(lastSeen).getTime()) / 1000;
    if (age < 10)  return 'fresh';
    if (age < 60)  return 'recent';
    if (age < 300) return 'stale';
    return 'dead';
}

// ── Utilities ──────────────────────────────────────────────────────────────
function getRssiClass(rssi) {
    if (rssi > -50) return 'rssi-excellent';
    if (rssi > -70) return 'rssi-good';
    return 'rssi-fair';
}

function formatDistance(m) {
    return m < 1 ? `${(m * 100).toFixed(0)} cm` : `${m.toFixed(1)} m`;
}

function getTimeAgo(ts) {
    const s = Math.floor((Date.now() - new Date(ts).getTime()) / 1000);
    if (s < 5)    return 'just now';
    if (s < 60)   return `${s}s ago`;
    if (s < 3600) return `${Math.floor(s/60)}m ago`;
    return `${Math.floor(s/3600)}h ago`;
}

function formatDateTime(ts) {
    return ts ? new Date(ts).toLocaleString() : '—';
}

function formatHexSpaced(hex) {
    return (hex.match(/.{1,2}/g) || []).join(' ');
}

function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}