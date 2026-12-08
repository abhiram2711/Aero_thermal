"""
Non-blocking Telegram alert sender for Aero Thermal Edge SAR Console.
Sends HTML summary (human count, severity, temperatures, coordinates, Google Maps link),
live location pin (sendLocation), and stitched RGB+Thermal snapshot (sendPhoto).
"""

import logging
import threading
import time
from typing import Optional
import cv2
import numpy as np
import requests

log = logging.getLogger("telegram_notifier")


class TelegramNotifier:
    def __init__(self, bot_token: str, chat_id: str, cooldown_s: float = 12.0, enabled: bool = True) -> None:
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.cooldown_s = cooldown_s
        self.enabled = enabled and bool(bot_token) and bool(chat_id)
        self._lock = threading.Lock()
        self._last_sent_s: float = 0.0

    def notify_async(
        self,
        *,
        detection_id: str,
        severity: str,
        category: str,
        human_count: int,
        peak_temp: Optional[float],
        ambient_temp: Optional[float],
        lat: Optional[float],
        lon: Optional[float],
        location_source: str,
        rgb_frame: Optional[np.ndarray] = None,
        thermal_snapshot_path: Optional[str] = None,
        force: bool = False,
    ) -> bool:
        if not self.enabled:
            return False

        now = time.time()
        with self._lock:
            if not force and (now - self._last_sent_s) < self.cooldown_s:
                return False
            self._last_sent_s = now

        rgb_copy = rgb_frame.copy() if rgb_frame is not None else None
        threading.Thread(
            target=self._send_worker,
            kwargs={
                "detection_id": detection_id,
                "severity": severity,
                "category": category,
                "human_count": human_count,
                "peak_temp": peak_temp,
                "ambient_temp": ambient_temp,
                "lat": lat,
                "lon": lon,
                "location_source": location_source,
                "rgb_frame": rgb_copy,
                "thermal_snapshot_path": thermal_snapshot_path,
            },
            daemon=True,
        ).start()
        return True

    def _send_worker(
        self,
        *,
        detection_id: str,
        severity: str,
        category: str,
        human_count: int,
        peak_temp: Optional[float],
        ambient_temp: Optional[float],
        lat: Optional[float],
        lon: Optional[float],
        location_source: str,
        rgb_frame: Optional[np.ndarray],
        thermal_snapshot_path: Optional[str],
    ) -> None:
        base_api = f"https://api.telegram.org/bot{self.bot_token}"
        temp_str = f"{peak_temp:.1f}°C" if peak_temp is not None else "—"
        amb_str = f"{ambient_temp:.1f}°C" if ambient_temp is not None else "—"

        if lat is not None and lon is not None:
            map_url = f"https://www.google.com/maps?q={lat},{lon}"
            loc_block = (
                f"📍 <b>Coordinates:</b> <code>{lat:.6f}, {lon:.6f}</code>\n"
                f"📡 <b>Location Source:</b> {location_source}\n"
                f"🗺️ <a href=\"{map_url}\">Open in Google Maps</a>"
            )
        else:
            loc_block = f"📍 <b>Coordinates:</b> Not estimated ({location_source})"

        msg_text = (
            f"🚨 <b>AERO THERMAL EDGE [{severity.upper()}]</b>\n\n"
            f"🆔 <b>ID:</b> <code>{detection_id}</code>\n"
            f"📋 <b>Category:</b> {category}\n"
            f"👥 <b>Estimated Humans:</b> <b>{human_count}</b>\n"
            f"🎯 <b>Peak Temp:</b> {temp_str}\n"
            f"🌡️ <b>Baseline Min:</b> {amb_str}\n"
            f"{loc_block}"
        )

        try:
            requests.post(
                f"{base_api}/sendMessage",
                data={"chat_id": self.chat_id, "text": msg_text, "parse_mode": "HTML"},
                timeout=8,
            )

            if lat is not None and lon is not None:
                requests.post(
                    f"{base_api}/sendLocation",
                    data={"chat_id": self.chat_id, "latitude": float(lat), "longitude": float(lon)},
                    timeout=8,
                )

            # Build stitched RGB + Thermal photo if available
            thm_img = cv2.imread(thermal_snapshot_path) if thermal_snapshot_path else None
            stitched = None
            if rgb_frame is not None and thm_img is not None:
                h = 320
                r_res = cv2.resize(rgb_frame, (int(rgb_frame.shape[1] * h / rgb_frame.shape[0]), h))
                t_res = cv2.resize(thm_img, (h, h))
                stitched = np.hstack([t_res, r_res])
            elif rgb_frame is not None:
                stitched = rgb_frame
            elif thm_img is not None:
                stitched = thm_img

            if stitched is not None:
                ok, buf = cv2.imencode(".jpg", stitched, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
                if ok:
                    requests.post(
                        f"{base_api}/sendPhoto",
                        data={"chat_id": self.chat_id, "caption": f"{detection_id} · {severity} · Humans: {human_count} · {temp_str}"},
                        files={"photo": ("alert.jpg", buf.tobytes(), "image/jpeg")},
                        timeout=10,
                    )
            log.info("Sent Telegram alert for %s (humans=%d)", detection_id, human_count)
        except Exception as exc:
            log.warning("Telegram send failed: %s", exc)
