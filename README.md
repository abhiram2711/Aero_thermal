# Aero Thermal Edge — Search-and-Rescue Intelligence Console

A dual-vision (ESP32-CAM RGB + AMG8833 8×8 Thermal) and AI-assisted search-and-rescue console for UAV operators and disaster-response coordinators.

## Quick Start

1. **Install Python dependencies:**
   ```powershell
   pip install -r requirements.txt
   ```
2. **Start the AI Fusion & Persistence Server:**
   ```powershell
   python ai_fusion_server.py --esp32-ws ws://<ESP32_S3_IP>:81/ws --cam-url http://<ESP32_CAM_IP>:81/stream
   ```
   - WebSocket stream: `ws://localhost:8765`
   - Replay & Export HTTP API: `http://localhost:8766`
3. **Serve the Frontend Console:**
   ```powershell
   python -m http.server 8085
   ```
   Open `http://localhost:8085` in Chrome or Edge.

## Configuration Reference (`config.py`)

All tunable parameters live in `config.py`:
- `NetworkConfig`: `frontend_port` (`8085`), `ws_port` (`8765`), `http_api_port` (`8766`), `broadcast_hz` (`20.0`), `link_warning_timeout_s` (`3.0`), `gps_stale_timeout_s` (`5.0`).
- `ThermalConfig`: `human_temp_min_c` (`29.5`), `human_temp_max_c` (`42.0`), `blob_min_cells` (`1`), `persistence_window_s` (`2.0`), `persistence_min_frames` (`4`), `stillness_max_drift_cells` (`0.75`).
- `AIConfig`: `model_path` (`yolov8n.pt`), `input_size` (`(640, 480)`), `rgb_conf_threshold` (`0.40`), `horizontal_aspect_ratio` (`1.15`).
- `CalibrationConfig`: `scale_x`, `scale_y`, `offset_x`, `offset_y`, `max_match_distance`, `cam_hfov_deg` (`62.0`), `cam_vfov_deg` (`48.0`).
- `AlertConfig`: `merge_radius_m` (`15.0`), `merge_window_s` (`30.0`), `escalation_after_s` (`60.0`), `telemetry_record_hz` (`1.0`).

## Dependencies

| Package | Version | Licence | Purpose |
| :--- | :--- | :--- | :--- |
| `ultralytics` | `8.4.22` | AGPL-3.0 | YOLOv8n RGB person detection |
| `opencv-python` | `4.13.0` | Apache-2.0 | Low-latency MJPEG capture (`CAP_PROP_BUFFERSIZE=1`) & snapshot encoding |
| `websockets` | `16.1.1` | BSD-3-Clause | Async WebSocket client (ESP32-S3) and server (dashboard) |
| `numpy` | `2.2.6` | BSD-3-Clause | 8×8 thermal matrix clustering & math |
| `Leaflet` (CDN) | `1.9.4` | BSD-2-Clause | Light interactive basemap with Cache API offline tile support |

## Realistic Operational Constraints

- **8×8 Sensor Resolution:** The AMG8833 has 64 pixels. At distance, a human-sized heat source may occupy only 1–2 cells. **Practical detection range is unmeasured** until field-tested.
- **No Through-Debris Sensing:** Thermal IR cannot see through concrete, soil, or dense rubble; a buried person may produce a faint surface anomaly or none at all.
- **Environmental False Positives:** Sun-heated surfaces, vehicles/engines, and animals frequently fall within `29.5–42.0 °C`. `Low` and `Medium` alerts require visual or field verification.
- **Flat-Ground Projection:** Detection coordinate estimation assumes flat terrain below the UAV and requires valid UAV GPS, altitude AGL, heading, and camera tilt. When any input is absent, detections are stored as `not estimated`.

## Running Tests

```powershell
python -m unittest discover -s tests -v
```

## Manual Hardware Verification Checklist

- [ ] **Optical–Thermal Alignment:** Place a heated target at known positions (centre, top-left, bottom-right) and record `scale_x/y`, `offset_x/y` in `config.py`.
- [ ] **Measured Detection Range:** Test a human-sized heat source at 2 m, 5 m, 10 m, 15 m, and 20 m and record the maximum reliable range.
- [ ] **Link-Loss Timing:** Disconnect ESP32-S3 Wi-Fi and verify the console marks link/UAV position stale after `link_warning_timeout_s`.
- [ ] **Frame Rate & Latency:** Confirm live FPS, inference time (ms), and end-to-end latency under full dual-stream load.
