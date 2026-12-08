"""
Aero Thermal Edge — Central Tunable Configuration
All detection thresholds, persistence windows, calibration parameters, and network
defaults live here so the field team can tune them after hardware tests.
"""

from dataclasses import dataclass
from typing import Tuple


@dataclass(frozen=True)
class NetworkConfig:
    frontend_host: str = "localhost"
    frontend_port: int = 8085
    ws_host: str = "localhost"
    ws_port: int = 8765
    http_api_port: int = 8766
    default_esp32_ws_url: str = "ws://192.168.4.1:81/ws"
    default_cam_url: str = "http://192.168.137.124:81/stream"
    broadcast_hz: float = 20.0
    link_warning_timeout_s: float = 3.0
    gps_stale_timeout_s: float = 5.0


@dataclass(frozen=True)
class ThermalConfig:
    # Human-surface temperature filter (°C). Depends on ambient temp, clothing, distance.
    # Example: in 25-27°C ambient indoor/shade, exposed skin is ~30-37°C.
    # In hot daytime sun (>35°C ambient), sun-heated surfaces can overlap this range.
    human_temp_min_c: float = 29.5
    human_temp_max_c: float = 42.0
    # Minimum number of connected 8x8 cells to form a candidate blob (1 = single cell)
    blob_min_cells: int = 1
    # Temporal persistence window (seconds) & minimum fraction of frames present
    persistence_window_s: float = 2.0
    persistence_min_frames: int = 4
    # Stillness threshold in normalized grid units over persistence window
    stillness_max_drift_cells: float = 0.75


@dataclass(frozen=True)
class AIConfig:
    model_path: str = "yolo11s.pt"
    fallback_model_path: str = "yolov8n.pt"
    model_name: str = "YOLO11s"
    model_version: str = "ultralytics-8.4.22"
    input_size: Tuple[int, int] = (640, 480)
    person_class_id: int = 0
    rgb_conf_threshold: float = 0.35
    # Bounding box aspect ratio (w / h) >= threshold suggests horizontal/lying posture
    horizontal_aspect_ratio: float = 1.15


@dataclass(frozen=True)
class CalibrationConfig:
    # Optical-to-thermal FOV alignment (calibrated once per hardware build).
    # Maps normalized RGB (x, y) -> normalized 8x8 thermal grid (u, v):
    # u = x * scale_x + offset_x, v = y * scale_y + offset_y
    scale_x: float = 1.0
    scale_y: float = 1.0
    offset_x: float = 0.0
    offset_y: float = 0.0
    # Maximum normalized Euclidean distance to consider an RGB box and thermal blob matched
    max_match_distance: float = 0.28
    # Camera horizontal/vertical FOV in degrees (for flat-ground projection)
    cam_hfov_deg: float = 62.0
    cam_vfov_deg: float = 48.0


@dataclass(frozen=True)
class AlertConfig:
    # Duplicate incident merging window: detections within this radius (m) and time (s) merge
    merge_radius_m: float = 15.0
    merge_window_s: float = 30.0
    # Unacknowledged alert visual escalation time (seconds)
    escalation_after_s: float = 60.0
    # Telemetry recording interval (Hz)
    telemetry_record_hz: float = 1.0


@dataclass(frozen=True)
class TelegramConfig:
    enabled: bool = True
    bot_token: str = "8875526209:AAETMIReZDaFuPtXv1ieQZvvZgMQ7liK6Xw"
    chat_id: str = "2063264516"
    cooldown_s: float = 12.0


NETWORK = NetworkConfig()
THERMAL = ThermalConfig()
AI = AIConfig()
CALIBRATION = CalibrationConfig()
ALERTS = AlertConfig()
TELEGRAM = TelegramConfig()
