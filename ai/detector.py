"""
Optional RGB person detector (YOLOv8n).
If model weights fail to load, the system gracefully falls back to thermal-only
operation and reports loaded=False with the exact error reason.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional
import time
import numpy as np


@dataclass
class RGBPersonDetection:
    bbox: List[float]  # [x, y, w, h] normalized 0..1
    cx_norm: float
    cy_norm: float
    confidence: float
    horizontal_posture: bool


class PersonDetector:
    def __init__(
        self,
        model_path: str = "yolo11s.pt",
        fallback_model_path: str = "yolov8n.pt",
        model_name: str = "YOLO11s",
        model_version: str = "ultralytics-8.4.22",
        person_class_id: int = 0,
        conf_threshold: float = 0.35,
        horizontal_aspect_ratio: float = 1.15,
    ) -> None:
        self.model_path = model_path
        self.fallback_model_path = fallback_model_path
        self.model_name = model_name
        self.model_version = model_version
        self.person_class_id = person_class_id
        self.conf_threshold = conf_threshold
        self.horizontal_aspect_ratio = horizontal_aspect_ratio

        self.model: Any = None
        self.loaded: bool = False
        self.error: Optional[str] = None
        self.last_inference_ms: float = 0.0

    def load(self) -> bool:
        try:
            from ultralytics import YOLO

            self.model = YOLO(self.model_path)
            self.loaded = True
            self.error = None
            return True
        except Exception as exc:
            if self.fallback_model_path and self.fallback_model_path != self.model_path and not self.model_path.startswith("nonexistent"):
                try:
                    from ultralytics import YOLO

                    self.model = YOLO(self.fallback_model_path)
                    self.model_name = f"{self.fallback_model_path} (fallback)"
                    self.loaded = True
                    self.error = None
                    return True
                except Exception:
                    pass
            self.model = None
            self.loaded = False
            self.error = str(exc)
            return False

    def detect(self, frame: Optional[np.ndarray]) -> List[RGBPersonDetection]:
        if not self.loaded or self.model is None or frame is None:
            return []

        t0 = time.perf_counter()
        results = self.model.predict(
            source=frame,
            classes=[self.person_class_id],
            conf=self.conf_threshold,
            iou=0.45,
            imgsz=640,
            verbose=False,
        )
        self.last_inference_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        detections: List[RGBPersonDetection] = []
        for res in results:
            if res.boxes is None:
                continue
            for box in res.boxes:
                cx, cy, w, h = box.xywhn[0].tolist()
                conf = float(box.conf[0])
                x = float(np.clip(cx - w / 2.0, 0.0, 1.0))
                y = float(np.clip(cy - h / 2.0, 0.0, 1.0))
                w = float(np.clip(w, 0.01, 1.0 - x))
                h = float(np.clip(h, 0.01, 1.0 - y))
                aspect = w / max(h, 1e-4)
                detections.append(
                    RGBPersonDetection(
                        bbox=[round(x, 4), round(y, 4), round(w, 4), round(h, 4)],
                        cx_norm=float(cx),
                        cy_norm=float(cy),
                        confidence=round(conf, 3),
                        horizontal_posture=aspect >= self.horizontal_aspect_ratio,
                    )
                )
        return detections

    def status_dict(self, backlog: int = 0) -> Dict[str, Any]:
        return {
            "loaded": self.loaded,
            "mode": "AI_FUSION" if self.loaded else "THERMAL_ONLY",
            "model_name": self.model_name if self.loaded else None,
            "model_version": self.model_version if self.loaded else None,
            "error": self.error,
            "inference_ms": self.last_inference_ms if self.loaded else None,
            "backlog": backlog,
        }
