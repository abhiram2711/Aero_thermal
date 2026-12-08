"""
ESP32-S3 Thermal Live + Laptop Webcam Dual Ground Station with AI Human Detection
==================================================================================
Stream URL: http://localhost:5050
"""

import json
import math
import re
import subprocess
import threading
import time
from pathlib import Path
import urllib.request
import cv2
from flask import Flask, Response, jsonify, render_template_string, request
from flask_cors import CORS
import numpy as np
import requests
import serial
import serial.tools.list_ports
from ultralytics import YOLO

app = Flask(__name__)
CORS(app)

# ── Configurations ────────────────────────────────────────────────────────────
THERMAL_PORT = "COM17"
THERMAL_BAUD = 115200
THERMAL_SIZE = 480
SAVE_DIR = Path("thermal_captures")
SAVE_DIR.mkdir(parents=True, exist_ok=True)

# ── Load YOLOv8 AI Model for Human Detection ──────────────────────────────────
print("[*] Loading YOLOv8 Human Detection AI Model...")
yolo_model = YOLO("yolov8n.pt")
print("[+] YOLOv8 Model Online!")

def auto_detect_esp32_port():
    """Auto-detects the active ESP32-S3 USB Serial port or falls back to THERMAL_PORT."""
    try:
        ports = list(serial.tools.list_ports.comports())
        for p in ports:
            hwid = (p.hwid or "").upper()
            desc = (p.description or "").upper()
            # Espressif ESP32-S3 USB Serial default VID:PID is 303A:1001
            if "303A:1001" in hwid or "ESPRESSIF" in desc:
                return p.device
        for p in ports:
            hwid = (p.hwid or "").upper()
            desc = (p.description or "").upper()
            if "BTHENUM" in hwid or "BLUETOOTH" in desc:
                continue
            if "USB" in desc or "USB" in hwid or "CH340" in hwid or "CP210" in hwid or "0403:6001" in hwid:
                return p.device
        for p in ports:
            if p.device.upper() == THERMAL_PORT.upper():
                return p.device
    except Exception:
        pass
    return THERMAL_PORT

# Camera configurations (defaulted to laptop webcam for normal view)
esp32_cam_url = "http://192.168.137.103:81/stream"
cam_source_mode = "WEBCAM"  # "WEBCAM" (Laptop Camera) or "ESP32_CAM"

# Telegram credentials
TELEGRAM_BOT_TOKEN = "8875526209:AAETMIReZDaFuPtXv1ieQZvvZgMQ7liK6Xw"
TELEGRAM_CHAT_ID = "2063264516"

# GPS State (Laptop Present Location)
BASE_LAT = 16.3007
BASE_LNG = 80.4639
LOCATION_CITY = "Locating..."
LOCATION_SOURCE = "Laptop Geolocation"
LOCATION_ACCURACY = 0.0
SIM_ALTITUDE = 25.0
gps_lock = threading.Lock()

def fetch_laptop_ip_location():
    """Fetches laptop's current real-world location via IP geolocation APIs."""
    global BASE_LAT, BASE_LNG, LOCATION_CITY, LOCATION_SOURCE
    endpoints = [
        ("http://ip-api.com/json", "ip-api"),
        ("https://ipinfo.io/json", "ipinfo")
    ]
    for url, prov in endpoints:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=4) as response:
                d = json.loads(response.read().decode())
                lat, lng = None, None
                city_str = ""
                if "lat" in d and "lon" in d:
                    lat, lng = float(d["lat"]), float(d["lon"])
                    city_str = f"{d.get('city', '')}, {d.get('regionName', '')}, {d.get('country', '')}"
                elif "loc" in d:
                    pts = d["loc"].split(",")
                    lat, lng = float(pts[0]), float(pts[1])
                    city_str = f"{d.get('city', '')}, {d.get('region', '')}, {d.get('country', '')}"
                
                if lat is not None and lng is not None:
                    with gps_lock:
                        # Don't overwrite if browser provided high-accuracy GPS
                        if "High-Accuracy" not in LOCATION_SOURCE:
                            BASE_LAT = round(lat, 6)
                            BASE_LNG = round(lng, 6)
                            LOCATION_CITY = city_str.strip(", ")
                            LOCATION_SOURCE = f"Laptop Geolocation ({prov})"
                    print(f"[Location] Laptop location locked: {BASE_LAT}, {BASE_LNG} ({LOCATION_CITY}) via {prov}")
                    return
        except Exception:
            pass

def location_sync_worker():
    """Background daemon to keep laptop location synchronized."""
    time.sleep(0.5)
    fetch_laptop_ip_location()
    while True:
        time.sleep(300)
        fetch_laptop_ip_location()

threading.Thread(target=location_sync_worker, daemon=True).start()

# Alert throttling
last_alert_time = 0
ALERT_COOLDOWN = 12.0  # seconds between Telegram messages
alert_lock = threading.Lock()

COLORMAPS = [
    ("INFERNO", cv2.COLORMAP_INFERNO),
    ("JET", cv2.COLORMAP_JET),
    ("HOT", cv2.COLORMAP_HOT),
    ("TURBO", cv2.COLORMAP_TURBO),
    ("PLASMA", cv2.COLORMAP_PLASMA),
]
active_colormap_idx = 0

# Shared frame buffers and AI detection state
thermal_lock = threading.Lock()
latest_thermal_jpeg = None
latest_thermal_frame = None
thermal_telemetry = {
    "ambient": 24.5,
    "peak": 36.8,
    "fps": 0.0,
    "target_locked": False,
    "status": "AI Human Detection Active",
    "port": THERMAL_PORT,
    "count": 0,
}

optical_lock = threading.Lock()
raw_optical_frame = None
latest_optical_jpeg = None
latest_optical_frame = None
optical_status = {"connected": False, "source": cam_source_mode, "url": esp32_cam_url}

latest_detected_boxes = []
boxes_lock = threading.Lock()


# ── GPS Calculation ───────────────────────────────────────────────────────────
def calculate_target_gps(drone_lat, drone_lng, altitude, frame_w, frame_h, cx, cy):
    fov_h = 60.0
    fov_v = 45.0
    off_x = (cx - (frame_w / 2)) / (frame_w / 2)
    off_y = ((frame_h / 2) - cy) / (frame_h / 2)
    gx = altitude * math.tan(math.radians(fov_h / 2)) * off_x
    gy = altitude * math.tan(math.radians(fov_v / 2)) * off_y
    t_lat = drone_lat + (gy / 111000.0)
    t_lng = drone_lng + (gx / (111000.0 * math.cos(math.radians(drone_lat))))
    return round(t_lat, 6), round(t_lng, 6)


# ── Telegram Alert Function ───────────────────────────────────────────────────
def trigger_telegram_alert(source_type, lat, lng, peak_t, ambient_t, count=1):
    def _send():
        try:
            map_url = f"https://www.google.com/maps?q={lat},{lng}"
            msg_text = (
                f"🚨 <b>SAR THERMAL ALERT: HEAT TARGET DETECTED</b> 🚨\n\n"
                f"👥 <b>Target / Victim Count:</b> <b>{count}</b>\n"
                f"🎯 <b>Target Peak Temp:</b> {peak_t:.1f}°C\n"
                f"🌡️ <b>Room Baseline:</b> {ambient_t:.1f}°C\n"
                f"📍 <b>Calculated GPS:</b> <code>{lat}, {lng}</code>\n"
                f"🚁 <b>Altitude:</b> {SIM_ALTITUDE}m\n"
                f"📡 <b>Location Source:</b> {LOCATION_SOURCE}\n\n"
                f"🗺️ <a href=\"{map_url}\">Open in Google Maps</a>"
            )

            # 1. Send HTML message
            requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                data={"chat_id": TELEGRAM_CHAT_ID, "text": msg_text, "parse_mode": "HTML"},
                timeout=8,
            )

            # 2. Send live location pin
            requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendLocation",
                data={"chat_id": TELEGRAM_CHAT_ID, "latitude": float(lat), "longitude": float(lng)},
                timeout=8,
            )

            # 3. Send stitched photo (Optical + Thermal)
            with thermal_lock:
                thm = latest_thermal_frame.copy() if latest_thermal_frame is not None else None
            with optical_lock:
                opt = latest_optical_frame.copy() if latest_optical_frame is not None else None

            h = 400
            if thm is not None:
                th_w = int(thm.shape[1] * (h / thm.shape[0]))
                thm_resized = cv2.resize(thm, (th_w, h))
            else:
                thm_resized = np.zeros((h, 400, 3), dtype=np.uint8)

            if opt is not None:
                op_w = int(opt.shape[1] * (h / opt.shape[0]))
                opt_resized = cv2.resize(opt, (op_w, h))
            else:
                opt_resized = np.zeros((h, 533, 3), dtype=np.uint8)
                cv2.putText(opt_resized, "OPTICAL STREAM", (40, 200), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 165, 255), 2)

            stitched = np.hstack([thm_resized, opt_resized])
            _, buf = cv2.imencode(".jpg", stitched, [int(cv2.IMWRITE_JPEG_QUALITY), 85])

            requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendPhoto",
                data={"chat_id": TELEGRAM_CHAT_ID, "caption": f"SAR Detection | Count: {count} | Peak: {peak_t:.1f}°C"},
                files={"photo": ("alert.jpg", buf.tobytes(), "image/jpeg")},
                timeout=10,
            )
            print(f"[Telegram] Alert sent: Count={count}, GPS=({lat}, {lng})")
        except Exception as err:
            print(f"[Telegram] Failed to send: {err}")

    threading.Thread(target=_send, daemon=True).start()


# ── Asynchronous AI Human Detection Worker (YOLOv8) ───────────────────────────
def optical_inference_worker():
    """Runs YOLOv8 AI inference asynchronously on optical frames without stalling stream FPS."""
    global latest_detected_boxes
    while True:
        frame = None
        with optical_lock:
            if raw_optical_frame is not None:
                frame = raw_optical_frame.copy()

        if frame is None:
            time.sleep(0.04)
            continue

        try:
            small = cv2.resize(frame, (480, 360))
            results = yolo_model(small, classes=[0], conf=0.45, imgsz=384, verbose=False)
            boxes = results[0].boxes
            parsed = []
            if boxes is not None and len(boxes) > 0:
                sx = 640.0 / 480.0
                sy = 480.0 / 360.0
                for b in boxes:
                    bx1, by1, bx2, by2 = map(float, b.xyxy[0])
                    conf = float(b.conf[0])
                    parsed.append((int(bx1 * sx), int(by1 * sy), int(bx2 * sx), int(by2 * sy), conf))

            with boxes_lock:
                latest_detected_boxes = parsed
        except Exception:
            pass

        time.sleep(0.06)

threading.Thread(target=optical_inference_worker, daemon=True).start()


# ── ESP32-S3 AMG8833 Standby Grid Renderer ────────────────────────────────────
def render_amg8833_standby(port_name, status_msg):
    """Renders a dedicated 8x8 sensor matrix standby view while listening for the ESP32-S3 AMG8833."""
    standby = np.zeros((THERMAL_SIZE, THERMAL_SIZE + 35, 3), dtype=np.uint8)

    # Draw the physical 8x8 AMG8833 sensor pixel grid (60x60 pixels per cell)
    cell_size = THERMAL_SIZE // 8
    for row in range(8):
        for col in range(8):
            x1, y1 = col * cell_size, row * cell_size
            cv2.rectangle(standby, (x1, y1), (x1 + cell_size, y1 + cell_size), (24, 28, 38), 1)

    # Top HUD banner
    cv2.rectangle(standby, (0, 0), (THERMAL_SIZE, 36), (15, 20, 30), -1)
    cv2.putText(standby, f"ESP32-S3 AMG8833 [{port_name}]", (15, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (0, 229, 255), 2)

    # Center status
    cv2.putText(standby, "AMG8833 THERMAL SENSOR", (35, THERMAL_SIZE // 2 - 20), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 255, 200), 2)
    cv2.putText(standby, status_msg, (20, THERMAL_SIZE // 2 + 15), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 165, 255), 1)
    cv2.putText(standby, f"Baud: {THERMAL_BAUD} | SDA=GPIO8 | SCL=GPIO9", (30, THERMAL_SIZE // 2 + 45), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (150, 150, 150), 1)

    # Gradient color bar on the right
    bar = np.linspace(255, 0, THERMAL_SIZE, dtype=np.uint8).reshape(THERMAL_SIZE, 1)
    bar = np.tile(bar, (1, 35))
    _, cmap_code = COLORMAPS[active_colormap_idx]
    bar_col = cv2.applyColorMap(bar, cmap_code)
    for pct, lbl in [(0.06, "45C"), (0.5, "32C"), (0.95, "20C")]:
        cv2.putText(bar_col, lbl, (2, int(THERMAL_SIZE * pct)), cv2.FONT_HERSHEY_SIMPLEX, 0.32, (255, 255, 255), 1)

    combined = np.hstack([standby[:, :THERMAL_SIZE], bar_col])
    _, jpeg = cv2.imencode(".jpg", combined, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
    return combined, jpeg.tobytes()


# ── Precompute static color bar to avoid rebuilding it every frame ────────────
_colorbar_cache = {}  # colormap_idx -> bar_col image

def get_colorbar(colormap_idx, peak_t, ambient, min_t):
    """Returns a rendered colour bar. The gradient is static; only labels change."""
    _, cmap_code = COLORMAPS[colormap_idx]
    bar = np.linspace(255, 0, THERMAL_SIZE, dtype=np.uint8).reshape(THERMAL_SIZE, 1)
    bar = np.tile(bar, (1, 35))
    bar_col = cv2.applyColorMap(bar, cmap_code)
    for pct, lbl in [(0.06, f"{peak_t:.1f}C"), (0.5, f"{(ambient+peak_t)/2:.1f}C"), (0.95, f"{min_t:.1f}C")]:
        cv2.putText(bar_col, lbl, (2, int(THERMAL_SIZE * pct)), cv2.FONT_HERSHEY_SIMPLEX, 0.32, (255, 255, 255), 1)
    return bar_col

# ── Render Physical ESP32-S3 AMG8833 Frame ─────────────────────────────────────
prev_thermal_grid = None

def render_amg8833_frame(raw_grid, colormap_idx):
    """
    Renders pure physical 8x8 AMG8833 thermal array with temporal noise filtering,
    adaptive human temperature thresholding, and jitter-free contour tracking.
    """
    global prev_thermal_grid

    # 1. Temporal EMA — single filter now (ESP32 no longer double-filters)
    #    alpha=0.5 → snappy real-time response with moderate noise suppression
    if prev_thermal_grid is None:
        grid = raw_grid.copy()
    else:
        grid = 0.5 * raw_grid + 0.5 * prev_thermal_grid
    prev_thermal_grid = grid.copy()

    ambient = float(np.median(grid))
    peak_t = float(np.max(grid))
    min_t = float(np.min(grid))

    if peak_t - min_t < 1.0:
        peak_t = min_t + 1.0

    norm = np.clip((grid - min_t) / (peak_t - min_t), 0, 1)
    g8 = np.uint8(norm * 255)

    # Gaussian blur + Bicubic upscale for smooth heatmap gradients
    g8_smooth = cv2.GaussianBlur(g8, (3, 3), 0.6)
    large = cv2.resize(g8_smooth, (THERMAL_SIZE, THERMAL_SIZE), interpolation=cv2.INTER_CUBIC)

    cmap_name, cmap_code = COLORMAPS[colormap_idx]
    heatmap = cv2.applyColorMap(large, cmap_code)

    # 2. Human Heat Signature Detection (tuned for AMG8833 8×8 at room temperature)
    # Gate: peak must be warmer than room AND above a human-skin baseline
    # Using a low delta (1.0°C) so we catch people at arm's reach in warm rooms
    is_human_present = (peak_t >= 28.5) and ((peak_t - ambient) >= 1.0)

    target_locked = False
    cx_lock, cy_lock = THERMAL_SIZE // 2, THERMAL_SIZE // 2
    count = 0

    if is_human_present:
        smooth_temp_grid = cv2.resize(grid, (THERMAL_SIZE, THERMAL_SIZE), interpolation=cv2.INTER_CUBIC)
        smooth_temp_grid = cv2.GaussianBlur(smooth_temp_grid, (9, 9), 1.2)

        # Threshold: pixels within 1.5°C of peak (catches full body, not just core)
        # But at least 0.8°C above ambient to reject cold-room noise
        human_thresh = max(ambient + 0.8, peak_t - 1.5)
        mask = cv2.inRange(smooth_temp_grid, human_thresh, 50.0)

        # Morphological filtering — smaller kernel keeps single-pixel AMG8833 blobs alive
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        kernel_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel_open)

        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        contours = sorted(contours, key=cv2.contourArea, reverse=True)

        for cnt in contours:
            area = cv2.contourArea(cnt)
            # AMG8833 upscaled: 1 sensor pixel ≈ 60×60=3600px² but EMA+blur shrinks it;
            # set floor at 800 so even a partial body blob registers
            if area > 800 and count < 4:
                x, y, w, h = cv2.boundingRect(cnt)
                M = cv2.moments(cnt)
                if M["m00"] != 0:
                    cx = int(M["m10"] / M["m00"])
                    cy = int(M["m01"] / M["m00"])

                    t_val = float(np.max(smooth_temp_grid[y : y + h, x : x + w]))

                    # Draw tactical tracking box and crosshair
                    cv2.rectangle(heatmap, (x, y), (x + w, y + h), (0, 255, 0), 2)
                    cv2.drawMarker(heatmap, (cx, cy), (0, 229, 255), cv2.MARKER_CROSS, 20, 2)

                    # Text badge with dark background so it is razor sharp
                    lbl = f"HUMAN: {t_val:.1f}C"
                    (lw, lh), _ = cv2.getTextSize(lbl, cv2.FONT_HERSHEY_SIMPLEX, 0.50, 2)
                    cv2.rectangle(heatmap, (x, max(0, y - 22)), (x + lw + 8, y), (15, 15, 15), -1)
                    cv2.putText(heatmap, lbl, (x + 4, y - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (0, 255, 0), 2)

                    if not target_locked:
                        cx_lock, cy_lock = cx, cy
                        target_locked = True
                    count += 1

    # 3. Clean Solid Top HUD Header (No overlapping text)
    cv2.rectangle(heatmap, (0, 0), (THERMAL_SIZE, 34), (15, 15, 15), -1)
    status_col = (0, 255, 0) if target_locked else (160, 160, 160)
    status_txt = f"TRACKING: {count} HUMAN" if target_locked else "SEARCHING / SCANNING"
    cv2.putText(heatmap, f"ESP32-S3 AMG8833 | AMB: {ambient:.1f}C | PEAK: {peak_t:.1f}C", (10, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (255, 255, 255), 1)

    # Bottom HUD status bar
    cv2.rectangle(heatmap, (0, THERMAL_SIZE - 28), (THERMAL_SIZE, THERMAL_SIZE), (15, 15, 15), -1)
    cv2.putText(heatmap, f"STATUS: {status_txt}", (10, THERMAL_SIZE - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.46, status_col, 2)

    combined = np.hstack([heatmap, get_colorbar(colormap_idx, peak_t, ambient, min_t)])
    return combined, ambient, peak_t, target_locked, count, cx_lock, cy_lock


# ── Thermal Stream Thread (Strictly Physical ESP32-S3 AMG8833) ────────────────
def thermal_thread():
    global latest_thermal_jpeg, latest_thermal_frame, thermal_telemetry, active_colormap_idx, last_alert_time

    # Pre-render initial dedicated AMG8833 standby screen
    init_frame, init_jpeg = render_amg8833_standby(THERMAL_PORT, "Connecting to ESP32-S3...")
    with thermal_lock:
        latest_thermal_frame = init_frame
        latest_thermal_jpeg = init_jpeg

    fps_timer = time.time()
    fps_count = 0

    while True:
        port = auto_detect_esp32_port()
        ser = None
        try:
            print(f"[Thermal] Connecting to ESP32-S3 on {port}...")
            sb_frame, sb_jpeg = render_amg8833_standby(port, f"Connecting to {port}...")
            with thermal_lock:
                latest_thermal_frame = sb_frame
                latest_thermal_jpeg = sb_jpeg
                thermal_telemetry["port"] = port
                thermal_telemetry["status"] = f"Connecting to {port}..."

            ser = serial.Serial(port, THERMAL_BAUD, timeout=1.0)
            time.sleep(0.1)
            ser.reset_input_buffer()

            print(f"[Thermal] Connected to ESP32-S3 on {port}!")
            sb_frame, sb_jpeg = render_amg8833_standby(port, f"Connected to {port} - Waiting for CSV...")
            with thermal_lock:
                latest_thermal_frame = sb_frame
                latest_thermal_jpeg = sb_jpeg
                thermal_telemetry["status"] = f"Connected ({port}) - Listening"

            temp_buf = []
            empty_streak = 0

            while True:
                # Flush only if buffer is very large (> 2 full frames worth)
                # A single frame is ~490 bytes; flushing at 350 was killing mid-frame data
                if ser.in_waiting > 1024:
                    ser.reset_input_buffer()
                    temp_buf = []
                    ser.readline()  # discard partial line

                raw = ser.readline()
                if not raw:
                    empty_streak += 1
                    if empty_streak >= 10:
                        sb_frame, sb_jpeg = render_amg8833_standby(port, f"Listening on {port} (Standby)...")
                        with thermal_lock:
                            latest_thermal_frame = sb_frame
                            latest_thermal_jpeg = sb_jpeg
                            thermal_telemetry["status"] = f"Listening on {port} (Standby)"
                        empty_streak = 0
                    time.sleep(0.01)
                    continue

                empty_streak = 0
                line = raw.decode("utf-8", errors="ignore").strip()
                if not line or line.startswith("#"):
                    if line.startswith("#"):
                        print(f"[ESP32-S3] {line}")
                        with thermal_lock:
                            thermal_telemetry["status"] = f"ESP32-S3: {line[:35]}"
                    continue

                nums = re.findall(r'[-+]?\d+\.?\d*', line)
                if not nums:
                    continue

                # Support single-line 64-value CSV or multi-line row accumulation
                if len(nums) == 64:
                    temps = [float(x) for x in nums]
                    temp_buf = []
                elif len(nums) == 8:
                    temp_buf.extend([float(x) for x in nums])
                    if len(temp_buf) == 64:
                        temps = list(temp_buf)
                        temp_buf = []
                    else:
                        continue
                elif len(nums) > 0:
                    temp_buf.extend([float(x) for x in nums])
                    if len(temp_buf) == 64:
                        temps = list(temp_buf)
                        temp_buf = []
                    elif len(temp_buf) > 64:
                        temp_buf = []
                        continue
                    else:
                        continue
                else:
                    continue

                # Render genuine physical AMG8833 sensor frame
                grid = np.array(temps, dtype=np.float32).reshape((8, 8))
                thm_img, amb, peak, locked, count, cx, cy = render_amg8833_frame(grid, active_colormap_idx)
                # Quality 75 is visually identical but ~40% faster than 88 for MJPEG
                ret_enc, jpeg_bytes = cv2.imencode(".jpg", thm_img, [int(cv2.IMWRITE_JPEG_QUALITY), 75])

                fps_count += 1
                now = time.time()
                if now - fps_timer >= 1.0:
                    thermal_telemetry["fps"] = round(fps_count / (now - fps_timer), 1)
                    fps_count = 0
                    fps_timer = now

                with thermal_lock:
                    latest_thermal_frame = thm_img
                    if ret_enc:
                        latest_thermal_jpeg = jpeg_bytes.tobytes()
                    thermal_telemetry["ambient"] = round(amb, 1)
                    thermal_telemetry["peak"] = round(peak, 1)
                    thermal_telemetry["target_locked"] = locked
                    thermal_telemetry["count"] = count
                    thermal_telemetry["status"] = f"ESP32-S3 AMG8833 Streaming ({port})"

                try:
                    ser.write(f"P:{count}\n".encode())
                except Exception:
                    pass

                # Telegram alert if heat target is detected by the AMG8833
                if locked:
                    with alert_lock:
                        if now - last_alert_time > ALERT_COOLDOWN:
                            with gps_lock:
                                lat_curr, lng_curr = BASE_LAT, BASE_LNG
                            t_lat, t_lng = calculate_target_gps(lat_curr, lng_curr, SIM_ALTITUDE, THERMAL_SIZE, THERMAL_SIZE, cx, cy)
                            trigger_telegram_alert("THERMAL", t_lat, t_lng, peak, amb, count=count)
                            last_alert_time = now

        except Exception as e:
            print(f"[Thermal] Serial error: {e}")
            sb_frame, sb_jpeg = render_amg8833_standby(port, f"Reconnecting ({e})...")
            with thermal_lock:
                latest_thermal_frame = sb_frame
                latest_thermal_jpeg = sb_jpeg
                thermal_telemetry["status"] = f"Offline / Reconnecting ({e})"
            if ser is not None:
                try:
                    ser.close()
                except Exception:
                    pass
            time.sleep(2)


# ── Optical Stream Thread (ESP32-CAM or Laptop Webcam with AI Detection) ──────
def optical_thread():
    global latest_optical_jpeg, latest_optical_frame, optical_status, cam_source_mode, esp32_cam_url, raw_optical_frame

    while True:
        if cam_source_mode == "ESP32_CAM":
            try:
                cap = cv2.VideoCapture(esp32_cam_url)
                if not cap.isOpened():
                    raise RuntimeError("Cannot open ESP32-CAM")

                optical_status["connected"] = True
                optical_status["source"] = "ESP32_CAM"
                while cam_source_mode == "ESP32_CAM":
                    ret, frame = cap.read()
                    if not ret:
                        break
                    frame = cv2.resize(frame, (640, 480))
                    with optical_lock:
                        raw_optical_frame = frame.copy()

                    annotated = frame.copy()
                    with boxes_lock:
                        boxes_to_draw = list(latest_detected_boxes)

                    human_count = len(boxes_to_draw)
                    for (x1, y1, x2, y2, conf_val) in boxes_to_draw:
                        cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 255, 0), 2)
                        lbl = f"HUMAN {conf_val*100:.0f}%"
                        cv2.putText(annotated, lbl, (x1, max(24, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 0), 2)
                        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
                        cv2.drawMarker(annotated, (cx, cy), (0, 229, 255), cv2.MARKER_CROSS, 20, 2)

                    cv2.putText(annotated, f"ESP32-CAM | HUMANS: {human_count}", (20, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 255, 0), 2)
                    _, jpeg = cv2.imencode(".jpg", annotated, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
                    with optical_lock:
                        latest_optical_frame = annotated
                        latest_optical_jpeg = jpeg.tobytes()
                    time.sleep(0.03)
                cap.release()
            except Exception:
                optical_status["connected"] = False
                blank = np.zeros((480, 640, 3), dtype=np.uint8)
                cv2.putText(blank, "ESP32-CAM Connecting...", (140, 220), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 165, 255), 2)
                cv2.putText(blank, f"URL: {esp32_cam_url}", (100, 260), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (200, 200, 200), 1)
                _, jpeg = cv2.imencode(".jpg", blank)
                with optical_lock:
                    latest_optical_frame = blank
                    latest_optical_jpeg = jpeg.tobytes()
                time.sleep(2)

        else:  # WEBCAM (Laptop Camera with AI Human Detection)
            cap = None
            try:
                print("[Webcam] Initializing Laptop HD Webcam via CAP_DSHOW...")
                cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
                if not cap.isOpened():
                    cap = cv2.VideoCapture(0)

                if cap.isOpened():
                    optical_status["connected"] = True
                    optical_status["source"] = "WEBCAM"
                    print("[Webcam] Laptop camera opened successfully!")

                    # Flush initial driver buffers
                    for _ in range(5):
                        cap.read()

                    fail_streak = 0
                    while cam_source_mode == "WEBCAM":
                        ret, frame = cap.read()
                        if not ret or frame is None or frame.size == 0:
                            fail_streak += 1
                            if fail_streak > 30:
                                print("[Webcam] Frame read streak empty, resetting capture device...")
                                break
                            time.sleep(0.03)
                            continue

                        fail_streak = 0
                        if frame.shape[0] != 480 or frame.shape[1] != 640:
                            frame = cv2.resize(frame, (640, 480))

                        with optical_lock:
                            raw_optical_frame = frame.copy()

                        annotated = frame.copy()
                        with boxes_lock:
                            boxes_to_draw = list(latest_detected_boxes)

                        human_count = len(boxes_to_draw)
                        for (x1, y1, x2, y2, conf_val) in boxes_to_draw:
                            cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 255, 0), 2)
                            lbl = f"HUMAN {conf_val*100:.0f}%"
                            cv2.putText(annotated, lbl, (x1, max(24, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 0), 2)
                            cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
                            cv2.drawMarker(annotated, (cx, cy), (0, 229, 255), cv2.MARKER_CROSS, 20, 2)

                        # Clean tactical HUD overlay for normal view
                        hud_bg = (0, 0, 180) if human_count > 0 else (15, 15, 15)
                        cv2.rectangle(annotated, (0, 0), (640, 36), hud_bg, -1)
                        t_now = time.strftime("%H:%M:%S")
                        with gps_lock:
                            hud_lat, hud_lng = BASE_LAT, BASE_LNG
                        cv2.putText(annotated, f"LAPTOP HD WEBCAM (LIVE) | HUMANS: {human_count} | {t_now} | GPS: {hud_lat:.4f}, {hud_lng:.4f}", (12, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (255, 255, 255), 1)

                        ret_enc, jpeg = cv2.imencode(".jpg", annotated, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
                        if ret_enc:
                            with optical_lock:
                                latest_optical_frame = annotated
                                latest_optical_jpeg = jpeg.tobytes()
                        time.sleep(0.03)

                    cap.release()
                else:
                    optical_status["connected"] = False
                    blank = np.zeros((480, 640, 3), dtype=np.uint8)
                    cv2.putText(blank, "LAPTOP WEBCAM CONNECTING...", (120, 240), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 165, 255), 2)
                    _, jpeg = cv2.imencode(".jpg", blank)
                    with optical_lock:
                        latest_optical_frame = blank
                        latest_optical_jpeg = jpeg.tobytes()
                    time.sleep(2)
            except Exception as e:
                print(f"[Webcam] Loop error: {e}")
                optical_status["connected"] = False
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:
                        pass
                time.sleep(2)


# ── Web UI Template ───────────────────────────────────────────────────────────
HTML_PAGE = """
<!DOCTYPE html>
<html>
<head>
    <title>ESP32-S3 Thermal + ESP32-CAM Ground Station</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        body {
            background: #0d1117;
            color: #c9d1d9;
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
            margin: 0;
            padding: 16px;
            display: flex;
            flex-direction: column;
            align-items: center;
        }
        h1 {
            margin: 0 0 12px 0;
            font-size: 22px;
            letter-spacing: 1px;
            color: #58a6ff;
            text-align: center;
        }
        .main-grid {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 16px;
            max-width: 1350px;
            width: 100%;
        }
        @media (max-width: 950px) {
            .main-grid { grid-template-columns: 1fr; }
        }
        .stream-card {
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 10px;
            padding: 14px;
            display: flex;
            flex-direction: column;
            align-items: center;
            box-shadow: 0 8px 24px rgba(0,0,0,0.5);
        }
        .stream-title {
            font-size: 15px;
            font-weight: 700;
            margin-bottom: 8px;
            color: #79c0ff;
            display: flex;
            justify-content: space-between;
            width: 100%;
        }
        .stream-box {
            position: relative;
            background: #000;
            border-radius: 8px;
            overflow: hidden;
            border: 2px solid #21262d;
            width: 100%;
            display: flex;
            justify-content: center;
            min-height: 380px;
        }
        img {
            max-width: 100%;
            height: auto;
            object-fit: contain;
            display: block;
        }
        .stats-bar {
            display: flex;
            justify-content: space-around;
            width: 100%;
            margin-top: 12px;
            gap: 10px;
        }
        .stat-item {
            background: #21262d;
            padding: 8px 12px;
            border-radius: 6px;
            text-align: center;
            flex: 1;
        }
        .stat-label {
            font-size: 10px;
            color: #8b949e;
            text-transform: uppercase;
        }
        .stat-value {
            font-size: 16px;
            font-weight: bold;
            color: #58a6ff;
            margin-top: 2px;
        }
        .controls-row {
            display: flex;
            gap: 10px;
            margin-top: 12px;
            width: 100%;
        }
        button, input {
            padding: 9px 12px;
            border-radius: 6px;
            border: 1px solid #30363d;
            font-size: 13px;
            font-weight: 600;
        }
        button {
            background: #238636;
            color: white;
            cursor: pointer;
            transition: 0.2s;
        }
        button:hover { background: #2ea043; }
        .btn-blue { background: #1f6feb; }
        .btn-blue:hover { background: #388bfd; }
        .btn-alert { background: #da3633; }
        .btn-alert:hover { background: #f85149; }
        input {
            background: #0d1117;
            color: #c9d1d9;
            flex: 1;
        }
        .location-banner {
            display: flex;
            justify-content: space-between;
            align-items: center;
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 8px;
            padding: 10px 16px;
            max-width: 1350px;
            width: 100%;
            margin-bottom: 14px;
            box-sizing: border-box;
        }
        .loc-left {
            display: flex;
            align-items: center;
            gap: 10px;
            flex-wrap: wrap;
        }
        .loc-title { font-weight: 700; font-size: 13px; color: #8b949e; }
        .loc-val { font-weight: 700; font-size: 14px; color: #58a6ff; font-family: monospace; }
        .loc-sub { font-size: 13px; color: #c9d1d9; }
        .loc-badge {
            background: #238636;
            color: white;
            font-size: 11px;
            font-weight: 600;
            padding: 3px 8px;
            border-radius: 12px;
        }
        .btn-map {
            background: #1f6feb;
            color: white;
            text-decoration: none;
            font-size: 12px;
            font-weight: 600;
            padding: 7px 14px;
            border-radius: 6px;
            transition: 0.2s;
            display: inline-block;
        }
        .btn-map:hover { background: #388bfd; }
    </style>
</head>
<body>
    <h1>🛸 ESP32-S3 THERMAL + LAPTOP WEBCAM LIVE GROUND STATION</h1>

    <!-- LAPTOP PRESENT LOCATION BANNER -->
    <div class="location-banner">
        <div class="loc-left">
            <span>📍</span>
            <span class="loc-title">LAPTOP LOCATION:</span>
            <span id="loc-coords" class="loc-val">Locating...</span>
            <span id="loc-city" class="loc-sub"></span>
            <span id="loc-source" class="loc-badge">Detecting...</span>
        </div>
        <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
            <input type="text" id="loc-input" placeholder="Type city, college, or lat,lng..." style="width:230px; padding:6px 10px; font-size:12px; border-radius:6px; border:1px solid #30363d; background:#0d1117; color:#c9d1d9;">
            <button class="btn-blue" onclick="setManualLocation()" style="padding:6px 12px; font-size:12px; border-radius:6px;">📍 Set Location</button>
            <a id="loc-map-btn" href="https://www.google.com/maps" target="_blank" class="btn-map">🗺️ View Map</a>
        </div>
    </div>

    <div class="main-grid">
        <!-- THERMAL VIEW -->
        <div class="stream-card">
            <div class="stream-title">
                <span>🔥 ESP32-S3 AMG8833 Thermal View</span>
                <span id="thermal-status" style="font-size:12px;color:#7ee787;">ESP32-S3 (COM17)</span>
            </div>
            <div class="stream-box">
                <img src="/thermal_feed" alt="Thermal Stream">
            </div>
            <div class="stats-bar">
                <div class="stat-item">
                    <div class="stat-label">Room Temp</div>
                    <div class="stat-value" id="room">-</div>
                </div>
                <div class="stat-item">
                    <div class="stat-label">Peak Temp</div>
                    <div class="stat-value" id="peak">-</div>
                </div>
                <div class="stat-item">
                    <div class="stat-label">Thermal FPS</div>
                    <div class="stat-value" id="fps">-</div>
                </div>
                <div class="stat-item">
                    <div class="stat-label">AI Humans</div>
                    <div class="stat-value" id="humans" style="color:#7ee787;">0</div>
                </div>
            </div>
            <div class="controls-row">
                <button class="btn-blue" style="flex:1" onclick="cycleThermalMap()">🎨 Cycle Colormap</button>
                <button style="flex:1" onclick="saveSnapshot()">📸 Save Snapshot</button>
                <button class="btn-alert" style="flex:1" onclick="sendTestAlert()">🚨 Test Telegram</button>
            </div>
        </div>

        <!-- OPTICAL VIEW -->
        <div class="stream-card">
            <div class="stream-title">
                <span>📷 Normal View (Laptop Webcam)</span>
                <span id="cam-source-label" style="font-size:12px;color:#58a6ff;">LAPTOP WEBCAM</span>
            </div>
            <div class="stream-box">
                <img src="/optical_feed" alt="Optical Stream">
            </div>
            <div style="width:100%; margin-top:12px;">
                <div style="font-size:11px; margin-bottom:4px; color:#8b949e;">ESP32-CAM Stream URL:</div>
                <div style="display:flex; gap:8px;">
                    <input type="text" id="esp-url" value="http://192.168.137.103:81/stream">
                    <button class="btn-blue" onclick="setEspUrl()">Connect IP</button>
                </div>
            </div>
            <div class="controls-row">
                <button style="flex:1" class="btn-blue" onclick="toggleSource('ESP32_CAM')">Use ESP32-CAM</button>
                <button style="flex:1" onclick="toggleSource('WEBCAM')">Use Laptop Webcam</button>
            </div>
        </div>
    </div>

    <script>
        // ── Auto-Location: always ask browser GPS on load, regardless of localStorage ──
        // localStorage is only used as a fast-start fallback while GPS resolves
        if ("geolocation" in navigator) {
            const savedLoc = localStorage.getItem('user_locked_location');

            // Seed the server immediately with any saved position while GPS warms up
            if (savedLoc) {
                try {
                    const parsed = JSON.parse(savedLoc);
                    fetch('/api/update_location', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({
                            lat: parsed.lat,
                            lng: parsed.lng,
                            accuracy: parsed.accuracy || 999,
                            source: parsed.source || 'User Saved Location'
                        })
                    }).catch(() => {});
                } catch (e) {}
            }

            function onGeoSuccess(pos) {
                const lat = pos.coords.latitude;
                const lng = pos.coords.longitude;
                const acc = pos.coords.accuracy;  // metres — lower = better

                // Always accept a fresh GPS fix that is either:
                //  1. More accurate than stored, OR
                //  2. No stored position exists yet
                let accept = true;
                try {
                    const stored = JSON.parse(localStorage.getItem('user_locked_location') || 'null');
                    // Only skip if stored was a deliberate manual set (accuracy flag = 0)
                    if (stored && stored.manual === true) accept = false;
                } catch (e) {}

                if (accept) {
                    // Overwrite localStorage with fresh GPS so next load starts accurate
                    localStorage.setItem('user_locked_location', JSON.stringify({
                        lat: lat, lng: lng, accuracy: acc,
                        source: 'Laptop GPS (Browser High-Accuracy)',
                        manual: false
                    }));
                    fetch('/api/update_location', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({
                            lat: lat, lng: lng, accuracy: acc,
                            source: 'Laptop GPS (Browser High-Accuracy) (\u00b1' + Math.round(acc) + 'm)'
                        })
                    }).catch(() => {});
                }
            }

            function onGeoError(err) {
                console.warn('Browser geolocation:', err.message);
                // Fall back: restore saved location from localStorage if GPS failed
                const savedLoc2 = localStorage.getItem('user_locked_location');
                if (savedLoc2) {
                    try {
                        const parsed = JSON.parse(savedLoc2);
                        fetch('/api/update_location', {
                            method: 'POST',
                            headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify({
                                lat: parsed.lat, lng: parsed.lng,
                                accuracy: parsed.accuracy || 999,
                                source: parsed.source || 'Saved Location (GPS unavailable)'
                            })
                        }).catch(() => {});
                    } catch (e) {}
                }
            }

            // Immediate one-shot high-accuracy GPS fix
            navigator.geolocation.getCurrentPosition(onGeoSuccess, onGeoError, {
                enableHighAccuracy: true,
                timeout: 12000,
                maximumAge: 0  // force fresh fix, never use cached
            });
            // Continuous watch for GPS drift / movement
            navigator.geolocation.watchPosition(onGeoSuccess, onGeoError, {
                enableHighAccuracy: true,
                timeout: 15000,
                maximumAge: 5000
            });
        } else {
            // No geolocation API — restore from localStorage only
            const savedLoc = localStorage.getItem('user_locked_location');
            if (savedLoc) {
                try {
                    const parsed = JSON.parse(savedLoc);
                    fetch('/api/update_location', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({
                            lat: parsed.lat, lng: parsed.lng,
                            accuracy: parsed.accuracy || 999,
                            source: parsed.source || 'Saved Location'
                        })
                    }).catch(() => {});
                } catch (e) {}
            }
        }

        async function setManualLocation() {
            const query = document.getElementById('loc-input').value.trim();
            if (!query) {
                alert('Please enter a city, college name, or coordinates (lat,lng)');
                return;
            }
            try {
                const res = await fetch('/api/set_location_query', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({query: query})
                });
                const d = await res.json();
                if (d.status === 'ok') {
                    // Mark as manual so GPS auto-update won't overwrite it
                    localStorage.setItem('user_locked_location', JSON.stringify({...d, manual: true}));
                    alert(`Location Updated to: ${d.city} (${d.lat}, ${d.lng})`);
                    updateTelemetry();
                } else {
                    alert('Could not find location: ' + (d.message || 'Unknown place'));
                }
            } catch (err) {
                alert('Error updating location: ' + err);
            }
        }

        async function updateTelemetry() {
            try {
                const res = await fetch('/telemetry');
                const data = await res.json();
                document.getElementById('room').innerText = (data.ambient != null ? data.ambient : '-') + ' °C';
                document.getElementById('peak').innerText = (data.peak != null ? data.peak : '-') + ' °C';
                document.getElementById('fps').innerText = (data.fps != null ? data.fps : '-') + ' FPS';
                document.getElementById('humans').innerText = data.count != null ? data.count : 0;
                if (data.status) {
                    document.getElementById('thermal-status').innerText = data.status;
                }
                if (data.optical_source) {
                    document.getElementById('cam-source-label').innerText = data.optical_source === 'WEBCAM' ? 'LAPTOP WEBCAM' : 'ESP32-CAM';
                }
                if (data.lat && data.lng) {
                    document.getElementById('loc-coords').innerText = data.lat.toFixed(6) + ', ' + data.lng.toFixed(6);
                    document.getElementById('loc-city').innerText = data.city ? '(' + data.city + ')' : '';
                    document.getElementById('loc-source').innerText = data.location_source || 'Laptop GPS';
                    if (data.map_url) {
                        document.getElementById('loc-map-btn').href = data.map_url;
                    }
                }
            } catch (e) {}
        }
        setInterval(updateTelemetry, 500);

        async function cycleThermalMap() {
            await fetch('/cycle_colormap', {method: 'POST'});
        }

        async function saveSnapshot() {
            const res = await fetch('/save_snapshot', {method: 'POST'});
            const data = await res.json();
            alert('Saved snapshot: ' + data.filename);
        }

        async function setEspUrl() {
            const url = document.getElementById('esp-url').value;
            await fetch('/set_cam_url', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({url: url})
            });
            alert('Updated ESP32-CAM URL: ' + url);
        }

        async function toggleSource(mode) {
            await fetch('/set_source_mode', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({mode: mode})
            });
            document.getElementById('cam-source-label').innerText = (mode === 'WEBCAM' ? 'LAPTOP WEBCAM' : 'ESP32-CAM');
        }

        async function sendTestAlert() {
            const res = await fetch('/test_telegram_alert', {method: 'POST'});
            const data = await res.json();
            alert('Telegram alert triggered! Status: ' + data.status);
        }
    </script>
</body>
</html>
"""


@app.route("/")
def index():
    return render_template_string(HTML_PAGE)


@app.route("/telemetry")
def telemetry():
    data = dict(thermal_telemetry)
    data["optical_source"] = cam_source_mode
    data["optical_connected"] = optical_status.get("connected", False)
    with gps_lock:
        data["lat"] = BASE_LAT
        data["lng"] = BASE_LNG
        data["city"] = LOCATION_CITY
        data["location_source"] = LOCATION_SOURCE
        data["accuracy"] = LOCATION_ACCURACY
        data["map_url"] = f"https://www.google.com/maps?q={BASE_LAT},{BASE_LNG}"
    return jsonify(data)


@app.route("/api/update_location", methods=["POST"])
def update_location():
    global BASE_LAT, BASE_LNG, LOCATION_CITY, LOCATION_SOURCE, LOCATION_ACCURACY
    data = request.get_json() or {}
    lat = data.get("lat")
    lng = data.get("lng")
    acc = data.get("accuracy", 0.0)
    src = data.get("source", "Laptop GPS (Browser High-Accuracy)")
    if lat is not None and lng is not None:
        with gps_lock:
            BASE_LAT = round(float(lat), 6)
            BASE_LNG = round(float(lng), 6)
            LOCATION_ACCURACY = round(float(acc), 1)
            LOCATION_SOURCE = f"{src} (±{round(float(acc))}m)"
        return jsonify({"status": "ok", "lat": BASE_LAT, "lng": BASE_LNG, "source": LOCATION_SOURCE})
    return jsonify({"status": "error", "message": "Invalid coordinates"}), 400


@app.route("/api/set_location_query", methods=["POST"])
def set_location_query():
    global BASE_LAT, BASE_LNG, LOCATION_CITY, LOCATION_SOURCE, LOCATION_ACCURACY
    data = request.get_json() or {}
    q = (data.get("query") or "").strip()
    if not q:
        return jsonify({"status": "error", "message": "Empty query"}), 400

    # 1. Coordinate format check (e.g. "16.5428, 81.5273")
    if "," in q:
        parts = [p.strip() for p in q.split(",")]
        try:
            plat = float(parts[0])
            plng = float(parts[1])
            with gps_lock:
                BASE_LAT = round(plat, 6)
                BASE_LNG = round(plng, 6)
                LOCATION_SOURCE = "User Set Coordinates (Exact)"
                LOCATION_CITY = f"{BASE_LAT:.4f}, {BASE_LNG:.4f}"
                LOCATION_ACCURACY = 5.0
            return jsonify({"status": "ok", "lat": BASE_LAT, "lng": BASE_LNG, "city": LOCATION_CITY, "source": LOCATION_SOURCE})
        except ValueError:
            pass

    # 2. OpenStreetMap Nominatim geocoding
    try:
        import urllib.parse
        encoded_q = urllib.parse.quote(q)
        req = urllib.request.Request(
            f"https://nominatim.openstreetmap.org/search?format=json&q={encoded_q}&limit=1",
            headers={"User-Agent": "SAR_Drone_AI_Station/2.0"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            results = json.loads(resp.read().decode())
            if results and len(results) > 0:
                top = results[0]
                lat = float(top["lat"])
                lng = float(top["lon"])
                disp_name = top.get("display_name", q)
                short_city = ", ".join(disp_name.split(",")[:3])
                with gps_lock:
                    BASE_LAT = round(lat, 6)
                    BASE_LNG = round(lng, 6)
                    LOCATION_CITY = short_city
                    LOCATION_SOURCE = "User Location (Search Geocoded)"
                    LOCATION_ACCURACY = 10.0
                return jsonify({"status": "ok", "lat": BASE_LAT, "lng": BASE_LNG, "city": short_city, "source": LOCATION_SOURCE})
            else:
                return jsonify({"status": "error", "message": f"Place '{q}' not found."}), 404
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/cycle_colormap", methods=["POST"])
def cycle_colormap():
    global active_colormap_idx
    active_colormap_idx = (active_colormap_idx + 1) % len(COLORMAPS)
    return jsonify({"colormap": COLORMAPS[active_colormap_idx][0]})


@app.route("/set_cam_url", methods=["POST"])
def set_cam_url():
    global esp32_cam_url, cam_source_mode
    data = request.get_json() or {}
    if "url" in data:
        esp32_cam_url = data["url"]
        cam_source_mode = "ESP32_CAM"
    return jsonify({"status": "ok", "url": esp32_cam_url})


@app.route("/set_source_mode", methods=["POST"])
def set_source_mode():
    global cam_source_mode
    data = request.get_json() or {}
    if "mode" in data:
        cam_source_mode = data["mode"]
    return jsonify({"status": "ok", "mode": cam_source_mode})


@app.route("/save_snapshot", methods=["POST"])
def save_snapshot():
    with thermal_lock:
        if latest_thermal_jpeg is not None:
            fname = SAVE_DIR / f"thermal_snapshot_{time.strftime('%Y%m%d_%H%M%S')}.png"
            img = cv2.imdecode(np.frombuffer(latest_thermal_jpeg, np.uint8), cv2.IMREAD_COLOR)
            cv2.imwrite(str(fname), img)
            return jsonify({"status": "ok", "filename": fname.name})
    return jsonify({"status": "error", "message": "No frame"})


@app.route("/test_telegram_alert", methods=["POST"])
def test_telegram_alert():
    trigger_telegram_alert("TEST", BASE_LAT, BASE_LNG, thermal_telemetry.get("peak", 36.5), thermal_telemetry.get("ambient", 25.0))
    return jsonify({"status": "sent", "lat": BASE_LAT, "lng": BASE_LNG})


@app.route("/thermal_feed")
def thermal_feed():
    def gen():
        while True:
            with thermal_lock:
                if latest_thermal_jpeg is not None:
                    yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + latest_thermal_jpeg + b"\r\n"
            time.sleep(0.04)

    return Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame")


@app.route("/optical_feed")
def optical_feed():
    def gen():
        while True:
            with optical_lock:
                if latest_optical_jpeg is not None:
                    yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + latest_optical_jpeg + b"\r\n"
            time.sleep(0.04)

    return Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame")


if __name__ == "__main__":
    t_therm = threading.Thread(target=thermal_thread, daemon=True)
    t_opt = threading.Thread(target=optical_thread, daemon=True)
    t_therm.start()
    t_opt.start()
    app.run(host="0.0.0.0", port=5050, threaded=True)
