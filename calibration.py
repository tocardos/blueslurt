#!/usr/bin/env python3
"""
BLE Distance Calibration Module
Fits path-loss model: RSSI = RSSI_0 - 10·n·log10(d)
across multiple devices and distance steps to produce
environment-specific (n, RSSI_0) parameters.
"""

import json
import math
import os
import threading
import time
from collections import defaultdict
from datetime import datetime

CALIBRATION_FILE = 'calibration.json'

# Defaults used when no calibration exists
DEFAULT_N      = 2.0   # free-space exponent (conservative)
DEFAULT_RSSI_0 = -59   # typical RSSI at 1 m

# How many seconds to collect readings at each distance step
MEASURE_DURATION = 8   # seconds


def load_calibration():
    """Return (n, rssi_0) from file, or defaults."""
    if os.path.exists(CALIBRATION_FILE):
        try:
            with open(CALIBRATION_FILE) as f:
                d = json.load(f)
            n      = float(d.get('n',      DEFAULT_N))
            rssi_0 = float(d.get('rssi_0', DEFAULT_RSSI_0))
            print(f"✓ Calibration loaded: n={n:.3f}  RSSI_0={rssi_0:.1f} dBm")
            return n, rssi_0
        except Exception as e:
            print(f"  Calibration file error: {e} — using defaults")
    return DEFAULT_N, DEFAULT_RSSI_0


def save_calibration(n, rssi_0, meta=None):
    data = {
        'n':      round(n, 4),
        'rssi_0': round(rssi_0, 2),
        'saved':  datetime.now().isoformat(),
        'meta':   meta or {},
    }
    with open(CALIBRATION_FILE, 'w') as f:
        json.dump(data, f, indent=2)
    print(f"✓ Calibration saved: n={n:.3f}  RSSI_0={rssi_0:.1f} dBm")


def estimate_distance(rssi, tx_power=None, n=None, rssi_0=None):
    """
    Compute estimated distance using calibrated or provided parameters.
    Falls back to tx_power if present and no calibration override.
    """
    if n is None or rssi_0 is None:
        _n, _r0 = load_calibration()
        n      = n      if n      is not None else _n
        rssi_0 = rssi_0 if rssi_0 is not None else _r0

    if tx_power is not None and -100 < tx_power < 10:
        # Use tx_power as RSSI_0 reference, keep fitted n
        ref = tx_power
    else:
        ref = rssi_0

    try:
        d = 10 ** ((ref - rssi) / (10 * n))
        return round(max(0.05, min(200.0, d)), 2)
    except Exception:
        return None


# ── Least-squares fit ────────────────────────────────────────────────────────

def _linreg(xs, ys):
    """
    Simple ordinary least squares: y = a + b·x
    Returns (a, b, r_squared)
    """
    n = len(xs)
    if n < 2:
        return None, None, None
    sx  = sum(xs)
    sy  = sum(ys)
    sxx = sum(x*x for x in xs)
    sxy = sum(x*y for x, y in zip(xs, ys))
    denom = n * sxx - sx * sx
    if abs(denom) < 1e-9:
        return None, None, None
    b = (n * sxy - sx * sy) / denom
    a = (sy - b * sx) / n
    # R²
    y_mean = sy / n
    ss_tot = sum((y - y_mean)**2 for y in ys)
    ss_res = sum((y - (a + b * x))**2 for x, y in zip(xs, ys))
    r2 = 1 - ss_res / ss_tot if ss_tot > 1e-9 else 1.0
    return a, b, r2


def fit_device(distance_rssi_pairs):
    """
    Given [(distance_m, mean_rssi), ...] for one device,
    fit RSSI = RSSI_0 - 10n·log10(d).

    Let x = log10(d), y = RSSI  →  y = RSSI_0 + (-10n)·x
    So: a = RSSI_0, b = -10n  →  n = -b/10
    Returns dict with n, rssi_0, r2, residuals.
    """
    if len(distance_rssi_pairs) < 2:
        return None

    xs = [math.log10(max(d, 0.1)) for d, _ in distance_rssi_pairs]
    ys = [r for _, r in distance_rssi_pairs]

    a, b, r2 = _linreg(xs, ys)
    if a is None:
        return None

    rssi_0 = a
    n_fit  = -b / 10.0

    # Clamp to physically reasonable range
    n_fit  = max(1.5, min(6.0, n_fit))
    rssi_0 = max(-90, min(-30, rssi_0))

    residuals = []
    for (d, rssi_meas), x in zip(distance_rssi_pairs, xs):
        predicted = rssi_0 + b * x
        residuals.append(round(rssi_meas - predicted, 2))

    return {
        'n':         round(n_fit,  4),
        'rssi_0':    round(rssi_0, 2),
        'r2':        round(r2,     4),
        'residuals': residuals,
    }


def aggregate_fits(device_fits):
    """
    Given a list of per-device fit dicts, compute weighted mean
    (weighted by R²) of n and rssi_0.
    Returns (n_mean, rssi_0_mean, per_device_summary).
    """
    valid = [f for f in device_fits if f and f.get('r2', 0) > 0.3]
    if not valid:
        # fall back to simple mean of all
        valid = [f for f in device_fits if f]
    if not valid:
        return DEFAULT_N, DEFAULT_RSSI_0, []

    total_w = sum(max(f['r2'], 0.01) for f in valid)
    n_mean      = sum(f['n']      * max(f['r2'], 0.01) for f in valid) / total_w
    rssi_0_mean = sum(f['rssi_0'] * max(f['r2'], 0.01) for f in valid) / total_w

    return round(n_mean, 4), round(rssi_0_mean, 2), valid


# ── Live session state ────────────────────────────────────────────────────────

class CalibrationSession:
    """
    Manages an in-progress calibration session.
    Called by the Flask route handlers.
    """

    def __init__(self):
        self.lock        = threading.Lock()
        self.active      = False
        self.devices     = {}   # address → name
        self.steps       = []   # [1.0, 2.0, 3.0, 5.0, 8.0] metres
        self.current_step_idx = 0
        self.collecting  = False
        self.collect_end = 0.0

        # measurements[address][step_idx] = [rssi, rssi, ...]
        self.measurements = defaultdict(lambda: defaultdict(list))

        self.results     = None   # filled after fit

    # ── session control ───────────────────────────────────────────────────────

    def start(self, device_addresses, steps, device_names=None):
        with self.lock:
            self.active           = True
            self.devices          = {a: (device_names or {}).get(a, a) for a in device_addresses}
            self.steps            = [float(s) for s in steps]
            self.current_step_idx = 0
            self.collecting       = False
            self.collect_end      = 0.0
            self.measurements     = defaultdict(lambda: defaultdict(list))
            self.results          = None
        print(f"✓ Calibration session started — {len(device_addresses)} devices, steps={steps}")

    def stop(self):
        with self.lock:
            self.active     = False
            self.collecting = False

    # ── measurement collection ────────────────────────────────────────────────

    def begin_measurement(self, step_idx=None):
        """Start collecting RSSI for the current (or given) step."""
        with self.lock:
            if step_idx is not None:
                self.current_step_idx = step_idx
            self.collecting  = True
            self.collect_end = time.time() + MEASURE_DURATION
        print(f"  Measuring step {self.current_step_idx} "
              f"({self.steps[self.current_step_idx]} m) for {MEASURE_DURATION}s …")

    def record_rssi(self, address, rssi):
        """Called by the scanner callback for every incoming packet."""
        with self.lock:
            if not self.active or not self.collecting:
                return
            if address not in self.devices:
                return
            if time.time() > self.collect_end:
                self.collecting = False
                return
            self.measurements[address][self.current_step_idx].append(rssi)

    def measurement_progress(self):
        """Return seconds remaining in current measurement window."""
        with self.lock:
            if not self.collecting:
                return 0
            return max(0.0, round(self.collect_end - time.time(), 1))

    def step_complete(self):
        """True if the measurement window has closed."""
        with self.lock:
            return self.collecting is False or time.time() >= self.collect_end

    def advance_step(self):
        """Move to next distance step. Returns True if more steps remain."""
        with self.lock:
            self.collecting = False
            self.current_step_idx += 1
            return self.current_step_idx < len(self.steps)

    # ── fit ───────────────────────────────────────────────────────────────────

    def compute_fit(self):
        """
        Run least-squares fit across all devices and steps.
        Stores results in self.results and returns them.
        """
        with self.lock:
            device_fits = []
            device_summaries = []

            for addr, name in self.devices.items():
                pairs = []
                step_data = []
                for idx, dist in enumerate(self.steps):
                    readings = self.measurements[addr][idx]
                    if readings:
                        mean_rssi = sum(readings) / len(readings)
                        pairs.append((dist, mean_rssi))
                        step_data.append({
                            'distance':   dist,
                            'mean_rssi':  round(mean_rssi, 2),
                            'n_readings': len(readings),
                            'min_rssi':   min(readings),
                            'max_rssi':   max(readings),
                            'std':        round(_std(readings), 2),
                        })
                    else:
                        step_data.append({
                            'distance':   dist,
                            'mean_rssi':  None,
                            'n_readings': 0,
                        })

                fit = fit_device(pairs)
                device_fits.append(fit)
                device_summaries.append({
                    'address': addr,
                    'name':    name,
                    'steps':   step_data,
                    'fit':     fit,
                })

            n_mean, rssi_0_mean, used_fits = aggregate_fits(device_fits)

            self.results = {
                'n':        n_mean,
                'rssi_0':   rssi_0_mean,
                'devices':  device_summaries,
                'n_devices_used': len(used_fits),
                'timestamp': datetime.now().isoformat(),
            }
            return self.results

    # ── status snapshot ───────────────────────────────────────────────────────

    def status(self):
        with self.lock:
            step_counts = {}
            for addr in self.devices:
                step_counts[addr] = {
                    idx: len(self.measurements[addr][idx])
                    for idx in range(len(self.steps))
                }
            return {
                'active':            self.active,
                'devices':           self.devices,
                'steps':             self.steps,
                'current_step_idx':  self.current_step_idx,
                'current_distance':  self.steps[self.current_step_idx] if self.active and self.current_step_idx < len(self.steps) else None,
                'collecting':        self.collecting,
                'seconds_remaining': max(0.0, round(self.collect_end - time.time(), 1)) if self.collecting else 0,
                'step_counts':       step_counts,
                'results':           self.results,
                'measure_duration':  MEASURE_DURATION,
            }


# ── helpers ───────────────────────────────────────────────────────────────────

def _std(values):
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    variance = sum((v - mean) ** 2 for v in values) / (len(values) - 1)
    return math.sqrt(variance)