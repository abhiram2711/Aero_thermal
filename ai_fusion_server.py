"""
Aero Thermal Edge - SAR AI Fusion, Persistence & Hardware Bridge Server
Preserves all existing WebSocket fields (cam_url, thermal, min, max, center,
detections, timestamp) and adds SAR intelligence telemetry, durable SQLite
persistence, replay API, and export endpoints.
"""

import argparse
import asyncio
import json
import logging
import os
import socket
import threading
import time
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from aiohttp import WSMsgType, web
import cv2
import numpy as np
import websockets

from ai.detector import PersonDetector
from ai.fusion import fuse_evidence
from ai.thermal_processor import PersistenceTracker, extract_blobs
from backend.geo_estimator import estimate_detection_location
from backend.storage import MissionStorage, utc_now_iso
from backend.telegram_notifier import TelegramNotifier
from config import AI, ALERTS, CALIBRATION, NETWORK, TELEGRAM, THERMAL

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("ai_fusion_server")

ESP32_WS_URL = os.getenv("ESP32_WS_URL", NETWORK.default_esp32_ws_url)
DEFAULT_CAM_URL = os.getenv("CAM_URL", NETWORK.default_cam_url)


class SharedState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.cam_url: str = DEFAULT_CAM_URL
        self.cam_url_override: bool = False
        self.cam_rotation: int = 0  # 0 | 90 | 180 | 270
        self.cam_scale: int = 2     # 1 (native) or 2 (2x cubic upscale when width < 1024)
        self.cam_width: int = 0
        self.cam_height: int = 0
        self.cam_connected: bool = False
        self.cam_last_frame_utc: Optional[str] = None
        self.cam_error: Optional[str] = "Awaiting stream"
        self.latest_frame: Optional[np.ndarray] = None
        self.latest_jpeg: Optional[bytes] = None
        self.frame_seq: int = 0
        self.frame_cond = threading.Condition()

        self.thermal: List[float] = [24.0] * 64
        self.min_temp: Optional[float] = None
        self.max_temp: Optional[float] = None
        self.center_temp: Optional[float] = None
        self.esp32_connected: bool = False
        self.esp32_last_frame_utc: Optional[str] = None
        self.esp32_error: Optional[str] = "Not connected"
        self.esp32_ws: Any = None

        # Real UAV telemetry fields (remain None unless firmware sends them)
        self.uav_telemetry: Dict[str, Any] = {
            "lat": None,
            "lon": None,
            "alt_agl_m": None,
            "heading_deg": None,
            "tilt_deg": None,
            "speed_mps": None,
            "fix_type": None,
            "satellites": None,
            "hdop": None,
            "battery_pct": None,
            "battery_v": None,
            "rssi_dbm": None,
            "flash_supported": True,
            "source": "uav_telemetry",
        }
        self.operator_gps: Optional[Dict[str, Any]] = None

        self.clients: Set[Any] = set()
        self.running: bool = True
        self.detection_seq: int = 0
        self.last_telemetry_record_s: float = 0.0
        self.alerts_dirty: bool = True
        self.cached_alerts: List[Dict[str, Any]] = []
        self.cached_timeline: List[Dict[str, Any]] = []
        self.last_cam_discover_s: float = 0.0
        self.mission_id: str = datetime.now(timezone.utc).strftime("MSN-%Y%m%d-%H%M%S")
        self.mission_name: str = f"SAR Mission {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%MZ')}"


state = SharedState()
storage = MissionStorage()
telegram = TelegramNotifier(
    bot_token=TELEGRAM.bot_token,
    chat_id=TELEGRAM.chat_id,
    cooldown_s=TELEGRAM.cooldown_s,
    enabled=TELEGRAM.enabled,
)


class CameraGrabber(threading.Thread):
    """Dedicated daemon thread that continuously grabs frames and drops stale ones."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.active_url: Optional[str] = None
        self.cap: Optional[cv2.VideoCapture] = None

    def _open_capture(self, url: str) -> None:
        if self.cap is not None:
            self.cap.release()
            self.cap = None
        log.info("Opening MJPEG stream: %s", url)
        cap = cv2.VideoCapture(url)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self.cap = cap
        self.active_url = url
        if not cap.isOpened():
            with state.lock:
                state.cam_connected = False
                state.cam_error = f"Unable to open {url}"

    def run(self) -> None:
        while state.running:
            with state.lock:
                target_url = state.cam_url

            if target_url != self.active_url or self.cap is None or not self.cap.isOpened():
                self._open_capture(target_url)
                if self.cap is None or not self.cap.isOpened():
                    time.sleep(1.0)
                    continue

            ret, frame = self.cap.read()
            if not ret or frame is None:
                with state.lock:
                    state.cam_connected = False
                    state.cam_error = "Stream read failed / disconnected"
                self.cap.release()
                self.cap = None
                time.sleep(0.5)
                continue

            with state.lock:
                rot = state.cam_rotation
                scale = state.cam_scale
            if rot == 90:
                frame = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
            elif rot == 180:
                frame = cv2.rotate(frame, cv2.ROTATE_180)
            elif rot == 270:
                frame = cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)

            out_frame = frame
            if scale == 2 and frame.shape[1] < 1024:
                out_frame = cv2.resize(
                    frame,
                    (frame.shape[1] * 2, frame.shape[0] * 2),
                    interpolation=cv2.INTER_CUBIC,
                )

            ok_enc, jpg = cv2.imencode(".jpg", out_frame, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
            with state.lock:
                state.latest_frame = frame
                state.cam_width = int(out_frame.shape[1])
                state.cam_height = int(out_frame.shape[0])
                if ok_enc:
                    state.latest_jpeg = jpg.tobytes()
                state.cam_connected = True
                state.cam_last_frame_utc = utc_now_iso()
                state.cam_error = None
            with state.frame_cond:
                state.frame_seq += 1
                state.frame_cond.notify_all()


def _save_snapshots(
    detection_id: str,
    rgb_frame: Optional[np.ndarray],
    thermal_flat: List[float],
) -> tuple[Optional[str], Optional[str]]:
    rgb_path: Optional[str] = None
    therm_path: Optional[str] = None

    if rgb_frame is not None:
        rgb_path = os.path.join(storage.snapshots_dir, f"{detection_id}_rgb.jpg")
        cv2.imwrite(rgb_path, rgb_frame)

    if len(thermal_flat) == 64:
        mat = np.array(thermal_flat, dtype=np.float32).reshape((8, 8))
        span = max(2.0, float(np.max(mat) - np.min(mat)))
        norm = np.clip((mat - np.min(mat)) / span * 255.0, 0, 255).astype(np.uint8)
        resized = cv2.resize(norm, (320, 320), interpolation=cv2.INTER_CUBIC)
        colored = cv2.applyColorMap(resized, cv2.COLORMAP_JET)
        therm_path = os.path.join(storage.snapshots_dir, f"{detection_id}_thermal.png")
        cv2.imwrite(therm_path, colored)

    return rgb_path, therm_path


def _cors_headers() -> Dict[str, str]:
    return {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "*",
    }


async def http_cam_stream(request: web.Request) -> web.StreamResponse:
    resp = web.StreamResponse(
        status=200,
        headers={
            **_cors_headers(),
            "Cache-Control": "no-store",
            "Content-Type": "multipart/x-mixed-replace; boundary=frame",
        },
    )
    await resp.prepare(request)
    last_seq = -1
    try:
        while state.running:
            with state.lock:
                seq = state.frame_seq
                jpg = state.latest_jpeg
            if seq != last_seq and jpg:
                last_seq = seq
                header = (
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(jpg)).encode("ascii")
                    + b"\r\n\r\n"
                )
                await resp.write(header + jpg + b"\r\n")
            else:
                await asyncio.sleep(0.03)
    except Exception:
        pass
    return resp


async def http_list_missions(request: web.Request) -> web.Response:
    return web.json_response({"missions": storage.list_missions()}, headers=_cors_headers())


async def http_replay_mission(request: web.Request) -> web.Response:
    mid = request.match_info["mid"]
    payload = {
        "mission_id": mid,
        "telemetry": storage.get_mission_telemetry(mid),
        "alerts": storage.get_alerts(mid),
        "timeline": storage.get_timeline(mid),
    }
    return web.json_response(payload, headers=_cors_headers())


async def http_export_mission(request: web.Request) -> web.Response:
    mid = request.match_info["mid"]
    fmt = request.match_info["fmt"]
    if fmt == "csv":
        return web.Response(text=storage.export_detections_csv(mid), content_type="text/csv", headers=_cors_headers())
    if fmt == "geojson":
        return web.Response(
            text=json.dumps(storage.export_geojson(mid), indent=2),
            content_type="application/geo+json",
            headers=_cors_headers(),
        )
    if fmt == "zip":
        return web.Response(body=storage.export_zip_bytes(mid), content_type="application/zip", headers=_cors_headers())
    return web.json_response({"error": "Unsupported export format"}, status=400, headers=_cors_headers())


async def http_snapshot(request: web.Request) -> web.Response:
    fname = os.path.basename(request.match_info["fname"])
    fpath = os.path.join(storage.snapshots_dir, fname)
    if os.path.isfile(fpath):
        ctype = "image/png" if fname.endswith(".png") else "image/jpeg"
        with open(fpath, "rb") as f:
            return web.Response(body=f.read(), content_type=ctype, headers=_cors_headers())
    return web.json_response({"error": "Snapshot not found"}, status=404, headers=_cors_headers())


async def _probe_port_81(ip: str, sem: asyncio.Semaphore) -> Optional[str]:
    async with sem:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(ip, 81), timeout=0.35)
            writer.close()
            await writer.wait_closed()
            return ip
        except Exception:
            return None


def _is_cam_stream(ip: str) -> bool:
    try:
        req = urllib.request.Request(f"http://{ip}:81/stream", method="GET")
        with urllib.request.urlopen(req, timeout=1.2) as resp:
            ctype = resp.headers.get("Content-Type", "")
            return "multipart/x-mixed-replace" in ctype or resp.status == 200
    except Exception:
        return False


async def discover_esp32_devices(force_cam: bool = False) -> None:
    """Fast-scan ARP neighbors first (<50ms), then local /24 subnets if needed, for port 81."""
    global ESP32_WS_URL
    arp_ips: List[str] = []
    try:
        proc = await asyncio.create_subprocess_exec(
            "arp", "-a", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=2.0)
        for line in out.decode(errors="ignore").splitlines():
            parts = line.split()
            if parts and (parts[0].startswith("192.168.137.") or parts[0].startswith("192.168.55.")):
                if not parts[0].endswith(".255") and not parts[0].endswith(".1"):
                    arp_ips.append(parts[0])
    except Exception:
        pass

    sem = asyncio.Semaphore(128)
    open_ips = [ip for ip in await asyncio.gather(*(_probe_port_81(ip, sem) for ip in arp_ips)) if ip]

    if not open_ips:
        prefixes = {"192.168.137"}
        try:
            for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
                parts = ip.split(".")
                if len(parts) == 4 and parts[0] in ("192", "10"):
                    prefixes.add(".".join(parts[:3]))
        except Exception:
            pass
        candidates = [f"{p}.{i}" for p in prefixes for i in range(2, 255)]
        open_ips = [ip for ip in await asyncio.gather(*(_probe_port_81(ip, sem) for ip in candidates)) if ip]

    for ip in open_ips:
        # Check if WebSocket thermal node
        try:
            async with websockets.connect(f"ws://{ip}:81/ws", open_timeout=1.5) as ws:
                msg = await asyncio.wait_for(ws.recv(), timeout=1.5)
                pkt = json.loads(msg)
                if isinstance(pkt, dict) and "thermal" in pkt:
                    ESP32_WS_URL = f"ws://{ip}:81/ws"
                    log.info("[AUTO-DISCOVER] Found ESP32-S3 thermal node at %s", ESP32_WS_URL)
                    continue
        except Exception:
            pass

        # Otherwise, port 81 is open and not a WS thermal node -> treat as ESP32-CAM MJPEG stream
        if force_cam or not state.cam_connected:
            new_cam = f"http://{ip}:81/stream"
            with state.lock:
                if state.cam_url != new_cam:
                    state.cam_url = new_cam
                    state.cam_url_override = True
                    state.latest_frame = None
                    log.info("[AUTO-DISCOVER] Found ESP32-CAM stream at %s", new_cam)


async def esp32_client_loop() -> None:
    """Connects as a WebSocket client to ESP32-S3 to receive 10 Hz thermal packets."""
    await discover_esp32_devices(force_cam=True)
    failures = 0
    while state.running:
        try:
            log.info("Connecting to ESP32-S3 at %s...", ESP32_WS_URL)
            async with websockets.connect(ESP32_WS_URL, ping_interval=10, ping_timeout=5) as ws:
                log.info("Connected to ESP32-S3 WebSocket.")
                failures = 0
                with state.lock:
                    state.esp32_ws = ws
                    state.esp32_connected = True
                    state.esp32_error = None
                async for message in ws:
                    try:
                        pkt = json.loads(message)
                        with state.lock:
                            if not state.cam_url_override and isinstance(pkt.get("cam_url"), str) and pkt["cam_url"]:
                                state.cam_url = pkt["cam_url"]
                            thermal = pkt.get("thermal")
                            if isinstance(thermal, list) and len(thermal) == 64:
                                state.thermal = [float(v) for v in thermal]
                                state.min_temp = float(pkt.get("min", min(state.thermal)))
                                state.max_temp = float(pkt.get("max", max(state.thermal)))
                                if "center" in pkt:
                                    state.center_temp = float(pkt["center"])
                                else:
                                    t = state.thermal
                                    state.center_temp = (t[27] + t[28] + t[35] + t[36]) / 4.0
                                state.esp32_last_frame_utc = utc_now_iso()
                            # Optional additive UAV telemetry fields from firmware
                            for key in ("lat", "lon", "alt_agl_m", "heading_deg", "tilt_deg", "speed_mps",
                                        "fix_type", "satellites", "hdop", "battery_pct", "battery_v", "rssi_dbm"):
                                if key in pkt:
                                    state.uav_telemetry[key] = pkt[key]
                    except (json.JSONDecodeError, TypeError, ValueError) as exc:
                        log.warning("Invalid ESP32-S3 packet: %s", exc)
        except Exception as exc:
            failures += 1
            with state.lock:
                state.esp32_connected = False
                state.esp32_error = str(exc)
            log.warning("ESP32-S3 connection error (%s). Retrying in 2s...", exc)
            if failures % 2 == 0:
                await discover_esp32_devices(force_cam=False)
        finally:
            with state.lock:
                state.esp32_ws = None
                state.esp32_connected = False
        await asyncio.sleep(2.0)


async def relay_command_to_esp32(cmd: str) -> None:
    with state.lock:
        ws = state.esp32_ws
    if ws is not None:
        try:
            await ws.send(cmd)
            log.info("Relayed command to ESP32-S3: %s", cmd)
        except Exception as exc:
            log.warning("Failed to relay command '%s': %s", cmd, exc)


async def handle_root_or_ws(request: web.Request) -> web.StreamResponse:
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return await dashboard_ws_handler(request)
    return web.json_response(
        {"status": "Aero Thermal Edge SAR Server Online", "mission_id": state.mission_id},
        headers=_cors_headers(),
    )


async def dashboard_ws_handler(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    state.clients.add(ws)
    log.info("Dashboard connected (%d total)", len(state.clients))
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            cmd = msg.data.strip()
            if cmd in ("FLASH_ON", "FLASH_OFF"):
                await relay_command_to_esp32(cmd)
                continue

            try:
                parsed = json.loads(cmd)
            except json.JSONDecodeError:
                continue
            if not isinstance(parsed, dict):
                continue

            action = parsed.get("cmd")
            if action in ("FLASH_ON", "FLASH_OFF"):
                await relay_command_to_esp32(action)
            elif action == "SET_CAM_URL" and isinstance(parsed.get("url"), str):
                new_url = parsed["url"].strip()
                if new_url:
                    with state.lock:
                        state.cam_url = new_url
                        state.cam_url_override = True
                        state.latest_frame = None
                    log.info("Updated ESP32-CAM stream URL to: %s", new_url)
            elif action == "SET_CAM_ROTATION":
                deg = int(parsed.get("deg", 0)) % 360
                if deg in (0, 90, 180, 270):
                    with state.lock:
                        state.cam_rotation = deg
                    log.info("Updated ESP32-CAM rotation to %d deg", deg)
            elif action == "SET_CAM_SCALE":
                sc = int(parsed.get("scale", 2))
                if sc in (1, 2):
                    with state.lock:
                        state.cam_scale = sc
                    log.info("Updated ESP32-CAM display scale to %dx", sc)
            elif action == "SET_OPERATOR_GPS" and parsed.get("lat") is not None and parsed.get("lon") is not None:
                with state.lock:
                    state.operator_gps = {
                        "lat": float(parsed["lat"]),
                        "lon": float(parsed["lon"]),
                        "accuracy_m": float(parsed.get("accuracy_m") or 25.0),
                    }
            elif action == "TEST_TELEGRAM":
                with state.lock:
                    lat = state.uav_telemetry.get("lat") or (state.operator_gps["lat"] if state.operator_gps else None)
                    lon = state.uav_telemetry.get("lon") or (state.operator_gps["lon"] if state.operator_gps else None)
                    loc_src = "UAV GPS" if state.uav_telemetry.get("lat") else ("Browser GPS (Ground Rig)" if state.operator_gps else "Not estimated")
                    f_copy = None if state.latest_frame is None else state.latest_frame.copy()
                    t_copy = list(state.thermal)
                    min_t = state.min_temp
                    max_t = state.max_temp
                _, test_therm = _save_snapshots("TEST-ALERT", None, t_copy)
                telegram.notify_async(
                    detection_id="TEST-ALERT",
                    severity="High",
                    category="Manual Telegram Test",
                    human_count=0,
                    peak_temp=max_t,
                    ambient_temp=min_t,
                    lat=lat,
                    lon=lon,
                    location_source=loc_src,
                    rgb_frame=f_copy,
                    thermal_snapshot_path=test_therm,
                    force=True,
                )
            elif action == "ALERT_ACTION":
                try:
                    storage.transition_alert(
                        detection_id=parsed["detection_id"],
                        new_status=parsed["new_status"],
                        operator=parsed.get("operator", "Operator"),
                        note=parsed.get("note", ""),
                        feedback=parsed.get("feedback"),
                    )
                    state.alerts_dirty = True
                    state.cached_alerts = storage.get_alerts(state.mission_id)
                    state.cached_timeline = storage.get_timeline(state.mission_id)[:50]
                    await ws.send_str(
                        json.dumps(
                            {
                                "type": "alerts_sync",
                                "alerts": state.cached_alerts,
                                "timeline": state.cached_timeline,
                            }
                        )
                    )
                except Exception as exc:
                    await ws.send_str(json.dumps({"type": "action_error", "error": str(exc)}))
    finally:
        state.clients.discard(ws)
        log.info("Dashboard disconnected (%d remaining)", len(state.clients))
    return ws


def _process_pipeline(
    detector: PersonDetector,
    tracker: PersistenceTracker,
    frame: Optional[np.ndarray],
    thermal: List[float],
    esp32_connected: bool,
    uav_snapshot: Dict[str, Any],
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    rgb_dets = detector.detect(frame)
    blobs: List[Any] = []
    if esp32_connected:
        mat = np.array(thermal, dtype=np.float32).reshape((8, 8))
        raw_blobs = extract_blobs(mat, THERMAL.human_temp_min_c, THERMAL.human_temp_max_c, THERMAL.blob_min_cells)
        blobs = tracker.update(raw_blobs, time.time())

    fused = fuse_evidence(rgb_dets, blobs, CALIBRATION, AI)

    # Persist Medium/High/Critical detections (Low transient spikes are shown in UI overlay/blobs without spamming alerts,
    # unless explicitly outside-filter persistent anomaly)
    for det in fused:
        sev = det["severity"]
        is_persistent = det["evidence"].get("thermal_persistent", False)
        if sev in ("Critical", "High", "Medium") or (sev == "Low" and is_persistent):
            state.detection_seq += 1
            det_id = f"AT-{datetime.now(timezone.utc).strftime('%y%m%d-%H%M%S')}-{state.detection_seq:04d}"
            bx, by, bw, bh = det["bbox"]
            if uav_snapshot.get("lat") is not None and uav_snapshot.get("lon") is not None:
                est = estimate_detection_location(
                    uav_lat=uav_snapshot.get("lat"),
                    uav_lon=uav_snapshot.get("lon"),
                    alt_agl_m=uav_snapshot.get("alt_agl_m"),
                    heading_deg=uav_snapshot.get("heading_deg"),
                    tilt_deg=uav_snapshot.get("tilt_deg"),
                    pixel_cx_norm=bx + bw / 2.0,
                    pixel_cy_norm=by + bh / 2.0,
                    hfov_deg=CALIBRATION.cam_hfov_deg,
                    vfov_deg=CALIBRATION.cam_vfov_deg,
                    gps_hdop=uav_snapshot.get("hdop"),
                )
                det_lat, det_lon, det_unc, loc_status, loc_reason = (
                    est.lat,
                    est.lon,
                    est.uncertainty_m,
                    est.method,
                    est.reason,
                )
            elif state.operator_gps is not None:
                det_lat = round(state.operator_gps["lat"], 6)
                det_lon = round(state.operator_gps["lon"], 6)
                det_unc = round(state.operator_gps["accuracy_m"], 1)
                loc_status = "browser_gps_ground_rig"
                loc_reason = "Ground-rig Browser GPS (no UAV GPS)"
            else:
                det_lat, det_lon, det_unc, loc_status, loc_reason = (
                    None,
                    None,
                    None,
                    "not estimated",
                    "No UAV GPS or Browser GPS",
                )

            rgb_snap, therm_snap = _save_snapshots(det_id, frame, thermal)
            storage.upsert_detection(
                mission_id=state.mission_id,
                detection_id=det_id,
                ts_utc=utc_now_iso(),
                lat=det_lat,
                lon=det_lon,
                uncertainty_m=det_unc,
                location_status=loc_status,
                location_reason=loc_reason,
                temp_c=det["peakTemp"],
                temp_basis="peak" if det["peakTemp"] is not None else None,
                severity=sev,
                category=det["category"],
                rule=det["rule"],
                evidence=det["evidence"],
                rgb_snapshot=rgb_snap,
                thermal_snapshot=therm_snap,
                merge_radius_m=ALERTS.merge_radius_m,
                merge_window_s=ALERTS.merge_window_s,
            )
            state.alerts_dirty = True
            if sev in ("Critical", "High", "Medium"):
                human_cnt = sum(1 for d in fused if d["severity"] in ("Critical", "High", "Medium"))
                telegram.notify_async(
                    detection_id=det_id,
                    severity=sev,
                    category=det["category"],
                    human_count=human_cnt,
                    peak_temp=det["peakTemp"],
                    ambient_temp=min(thermal) if len(thermal) == 64 else None,
                    lat=det_lat,
                    lon=det_lon,
                    location_source=loc_reason or loc_status,
                    rgb_frame=frame,
                    thermal_snapshot_path=therm_snap,
                )

    blob_dicts = [
        {
            "bbox": b.bbox,
            "peak_c": b.peak_c,
            "mean_c": b.mean_c,
            "size": b.size,
            "in_filter": b.in_filter,
            "is_persistent": b.is_persistent,
        }
        for b in blobs
    ]
    return fused, blob_dicts


async def broadcast_loop(detector: PersonDetector, tracker: PersistenceTracker) -> None:
    interval = 1.0 / NETWORK.broadcast_hz
    loop = asyncio.get_running_loop()

    while state.running:
        t0 = time.perf_counter()
        with state.lock:
            frame = None if state.latest_frame is None else state.latest_frame.copy()
            cam_url = state.cam_url
            thermal = list(state.thermal)
            min_t = state.min_temp
            max_t = state.max_temp
            center_t = state.center_temp
            esp32_ok = state.esp32_connected
            esp32_utc = state.esp32_last_frame_utc
            esp32_err = state.esp32_error
            cam_ok = state.cam_connected
            cam_utc = state.cam_last_frame_utc
            cam_err = state.cam_error
            uav_snap = dict(state.uav_telemetry)

        detections, blobs = await loop.run_in_executor(
            None, _process_pipeline, detector, tracker, frame, thermal, esp32_ok, uav_snap
        )

        # Periodically auto-discover ESP32-CAM if camera is disconnected
        now_s = time.time()
        if not cam_ok and (now_s - state.last_cam_discover_s) >= 10.0:
            state.last_cam_discover_s = now_s
            asyncio.create_task(discover_esp32_devices(force_cam=True))

        # Record 1 Hz telemetry
        if now_s - state.last_telemetry_record_s >= (1.0 / ALERTS.telemetry_record_hz):
            state.last_telemetry_record_s = now_s
            storage.record_telemetry(
                state.mission_id,
                {"uav": uav_snap, "min_temp": min_t, "max_temp": max_t, "center_temp": center_t},
            )

        if state.alerts_dirty or not state.cached_alerts:
            state.cached_alerts = storage.get_alerts(state.mission_id)
            state.cached_timeline = storage.get_timeline(state.mission_id)[:50]
            state.alerts_dirty = False

        if state.clients:
            confirmed_humans = sum(1 for d in detections if d["severity"] in ("Critical", "High"))
            thermal_candidates = sum(1 for d in detections if d["severity"] == "Medium")
            payload = json.dumps(
                {
                    # Preserved legacy fields
                    "cam_url": cam_url,
                    "cam_proxy_path": "/cam/stream",
                    "cam_proxy_url": f"http://{NETWORK.ws_host}:{NETWORK.ws_port}/cam/stream",
                    "thermal": thermal if esp32_ok else None,
                    "min": round(min_t, 2) if min_t is not None else None,
                    "max": round(max_t, 2) if max_t is not None else None,
                    "center": round(center_t, 2) if center_t is not None else None,
                    "detections": detections,
                    "timestamp": int(now_s * 1000),
                    # Additive SAR intelligence fields
                    "mission": {"id": state.mission_id, "name": state.mission_name},
                    "ai_status": detector.status_dict(),
                    "human_summary": {
                        "total": confirmed_humans + thermal_candidates,
                        "confirmed": confirmed_humans,
                        "thermal_candidates": thermal_candidates,
                    },
                    "thermal_blobs": blobs,
                    "uav_telemetry": uav_snap,
                    "sensor_health": {
                        "esp32_s3": {"connected": esp32_ok, "last_frame_utc": esp32_utc, "error": esp32_err},
                        "esp32_cam": {
                            "connected": cam_ok,
                            "last_frame_utc": cam_utc,
                            "url": cam_url,
                            "error": cam_err,
                            "width": state.cam_width or None,
                            "height": state.cam_height or None,
                        },
                    },
                    "alerts": state.cached_alerts,
                    "timeline": state.cached_timeline,
                }
            )

            stale = []
            for client in list(state.clients):
                try:
                    await client.send_str(payload)
                except Exception:
                    stale.append(client)
            for client in stale:
                state.clients.discard(client)

        elapsed = time.perf_counter() - t0
        await asyncio.sleep(max(0.005, interval - elapsed))


async def main() -> None:
    storage.create_mission(state.mission_id, state.mission_name)
    state.detection_seq = storage.next_detection_seq()

    detector = PersonDetector(
        model_path=AI.model_path,
        fallback_model_path=AI.fallback_model_path,
        model_name=AI.model_name,
        model_version=AI.model_version,
        person_class_id=AI.person_class_id,
        conf_threshold=AI.rgb_conf_threshold,
        horizontal_aspect_ratio=AI.horizontal_aspect_ratio,
    )
    if detector.load():
        log.info("Loaded AI model: %s (%s)", detector.model_name, AI.model_version)
    else:
        log.warning("AI model unavailable (%s). Running in THERMAL_ONLY mode.", detector.error)

    tracker = PersistenceTracker(
        window_s=THERMAL.persistence_window_s,
        min_frames=THERMAL.persistence_min_frames,
        stillness_max_drift_cells=THERMAL.stillness_max_drift_cells,
    )

    grabber = CameraGrabber()
    grabber.start()

    app = web.Application()
    app.router.add_get("/", handle_root_or_ws)
    app.router.add_get("/ws", dashboard_ws_handler)
    app.router.add_get("/cam/stream", http_cam_stream)
    app.router.add_get("/api/missions", http_list_missions)
    app.router.add_get("/api/missions/{mid}/replay", http_replay_mission)
    app.router.add_get("/api/missions/{mid}/export/{fmt}", http_export_mission)
    app.router.add_get("/snapshots/{fname}", http_snapshot)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, NETWORK.ws_host, NETWORK.ws_port)
    await site.start()
    log.info("Unified HTTP + WebSocket Server listening on http://%s:%d (ws://%s:%d/ws)",
             NETWORK.ws_host, NETWORK.ws_port, NETWORK.ws_host, NETWORK.ws_port)

    try:
        await asyncio.gather(
            esp32_client_loop(),
            broadcast_loop(detector, tracker),
        )
    finally:
        state.running = False
        await runner.cleanup()
        storage.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Aero Thermal Edge SAR AI Fusion Server")
    parser.add_argument("--esp32-ws", default=ESP32_WS_URL, help="ESP32-S3 WebSocket URL")
    parser.add_argument("--cam-url", default=DEFAULT_CAM_URL, help="ESP32-CAM MJPEG stream URL")
    args = parser.parse_args()

    ESP32_WS_URL = args.esp32_ws
    state.cam_url = args.cam_url
    if args.cam_url != DEFAULT_CAM_URL:
        state.cam_url_override = True

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        state.running = False
        log.info("Shutting down AI Fusion Server.")
