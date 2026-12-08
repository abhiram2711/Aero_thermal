"""
Severity rules for Aero Thermal Edge SAR detections.
Applies rules strictly in order and stops at the first match.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class SeverityClassification:
    severity: str  # "Critical" | "High" | "Medium" | "Low"
    category: str
    rule: str


def classify_detection(
    *,
    has_rgb_person: bool,
    rgb_above_threshold: bool,
    has_thermal_blob: bool,
    thermal_in_filter: bool,
    is_persistent: bool,
    has_posture_or_stillness_cue: bool,
    weak_thermal_support: bool = False,
) -> SeverityClassification:
    """
    Severity rules (apply in order, stop at first match):
    1. Critical: "Possible survivor, verify immediately"
       RGB person above threshold AND matched thermal blob within filter AND >=1 stillness/posture cue.
    2. High: "Strong potential human detection"
       RGB person above threshold AND matched thermal blob within filter, without posture/stillness cue.
    3. Medium: "Unverified thermal signature"
       Persistent thermal blob within filter with no RGB match, OR RGB match with weak thermal support.
    4. Low: "Thermal anomaly, investigate"
       Blob outside filter, OR transient single-frame reading.
    """
    if has_rgb_person and rgb_above_threshold and has_thermal_blob and thermal_in_filter and has_posture_or_stillness_cue:
        return SeverityClassification(
            severity="Critical",
            category="Possible survivor, verify immediately",
            rule="RGB person + thermal in-filter + posture/stillness cue",
        )

    if has_rgb_person and rgb_above_threshold and has_thermal_blob and thermal_in_filter:
        return SeverityClassification(
            severity="High",
            category="Strong potential human detection",
            rule="RGB person + thermal in-filter (no posture/stillness cue)",
        )

    if (has_thermal_blob and thermal_in_filter and is_persistent and not has_rgb_person) or (
        has_rgb_person and rgb_above_threshold and weak_thermal_support
    ):
        return SeverityClassification(
            severity="Medium",
            category="Unverified thermal signature",
            rule="Persistent thermal in-filter without RGB match, or RGB with weak thermal support",
        )

    return SeverityClassification(
        severity="Low",
        category="Thermal anomaly, investigate",
        rule="Thermal blob outside filter or transient single-frame reading",
    )
