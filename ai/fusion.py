"""
Optical-to-thermal fusion:
Projects RGB person boxes into the calibrated 8x8 thermal coordinate space,
matches candidate thermal blobs, preserves separate evidence scores, and computes
a transparent combined confidence score + severity classification.
"""

from typing import Any, Dict, List, Optional
import math

from ai.detector import RGBPersonDetection
from ai.severity import classify_detection
from ai.thermal_processor import ThermalBlob
from config import AIConfig, CalibrationConfig


def project_rgb_to_thermal(cx: float, cy: float, cal: CalibrationConfig) -> tuple[float, float]:
    u = cx * cal.scale_x + cal.offset_x
    v = cy * cal.scale_y + cal.offset_y
    return u, v


def _thermal_evidence_score(blob: ThermalBlob) -> float:
    if not blob.in_filter:
        return 0.25
    base = 0.55 if blob.is_persistent else 0.30
    size_bonus = min(0.20, blob.size * 0.05)
    return round(min(0.95, base + size_bonus), 3)


def fuse_evidence(
    rgb_detections: List[RGBPersonDetection],
    thermal_blobs: List[ThermalBlob],
    cal: CalibrationConfig,
    ai_cfg: AIConfig,
) -> List[Dict[str, Any]]:
    fused: List[Dict[str, Any]] = []
    matched_blob_indices = set()

    for rgb in rgb_detections:
        u, v = project_rgb_to_thermal(rgb.cx_norm, rgb.cy_norm, cal)
        best_idx: Optional[int] = None
        best_dist = float("inf")

        for idx, blob in enumerate(thermal_blobs):
            if idx in matched_blob_indices:
                continue
            dist = math.hypot(u - blob.cx_norm, v - blob.cy_norm)
            if dist <= cal.max_match_distance and dist < best_dist:
                best_dist = dist
                best_idx = idx

        blob = thermal_blobs[best_idx] if best_idx is not None else None
        if best_idx is not None:
            matched_blob_indices.add(best_idx)

        rgb_score = rgb.confidence
        thermal_score = _thermal_evidence_score(blob) if blob else 0.0
        match_quality = round(max(0.0, 1.0 - (best_dist / cal.max_match_distance)), 3) if blob else 0.0
        has_cue = rgb.horizontal_posture or (blob.is_still if blob else False)
        weak_support = blob is None or not blob.in_filter

        sev = classify_detection(
            has_rgb_person=True,
            rgb_above_threshold=rgb.confidence >= ai_cfg.rgb_conf_threshold,
            has_thermal_blob=blob is not None,
            thermal_in_filter=blob.in_filter if blob else False,
            is_persistent=blob.is_persistent if blob else False,
            has_posture_or_stillness_cue=has_cue,
            weak_thermal_support=weak_support,
        )

        combined = round(0.6 * rgb_score + 0.4 * thermal_score, 3)

        fused.append(
            {
                # Preserved legacy fields
                "label": sev.category,
                "bbox": rgb.bbox,
                "confidence": combined,
                "peakTemp": blob.peak_c if blob else None,
                # Additive SAR intelligence fields
                "severity": sev.severity,
                "category": sev.category,
                "rule": sev.rule,
                "evidence": {
                    "rgb_score": rgb_score,
                    "thermal_score": thermal_score,
                    "match_quality": match_quality,
                    "combined_score": combined,
                    "horizontal_posture": rgb.horizontal_posture,
                    "thermal_still": blob.is_still if blob else False,
                    "thermal_persistent": blob.is_persistent if blob else False,
                },
                "thermal_blob": {
                    "bbox": blob.bbox,
                    "peak_c": blob.peak_c,
                    "mean_c": blob.mean_c,
                    "size": blob.size,
                    "in_filter": blob.in_filter,
                    "basis": "peak" if blob else None,
                }
                if blob
                else None,
            }
        )

    # Unmatched thermal blobs (e.g. smoke/darkness or thermal-only mode)
    for idx, blob in enumerate(thermal_blobs):
        if idx in matched_blob_indices:
            continue

        thermal_score = _thermal_evidence_score(blob)
        sev = classify_detection(
            has_rgb_person=False,
            rgb_above_threshold=False,
            has_thermal_blob=True,
            thermal_in_filter=blob.in_filter,
            is_persistent=blob.is_persistent,
            has_posture_or_stillness_cue=blob.is_still,
            weak_thermal_support=False,
        )

        fused.append(
            {
                "label": sev.category,
                "bbox": blob.bbox,
                "confidence": thermal_score,
                "peakTemp": blob.peak_c,
                "severity": sev.severity,
                "category": sev.category,
                "rule": sev.rule,
                "evidence": {
                    "rgb_score": 0.0,
                    "thermal_score": thermal_score,
                    "match_quality": 0.0,
                    "combined_score": thermal_score,
                    "horizontal_posture": False,
                    "thermal_still": blob.is_still,
                    "thermal_persistent": blob.is_persistent,
                },
                "thermal_blob": {
                    "bbox": blob.bbox,
                    "peak_c": blob.peak_c,
                    "mean_c": blob.mean_c,
                    "size": blob.size,
                    "in_filter": blob.in_filter,
                    "basis": "peak",
                },
            }
        )

    return fused
