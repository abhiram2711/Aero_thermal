"""
Detection coordinate estimation using flat-ground projection from UAV pose.
Never fabricates coordinates when required pose inputs are absent.
"""

from dataclasses import dataclass
from typing import Optional
import math


EARTH_RADIUS_M = 6371000.0


@dataclass(frozen=True)
class LocationEstimate:
    estimated: bool
    lat: Optional[float]
    lon: Optional[float]
    uncertainty_m: Optional[float]
    method: str
    reason: Optional[str] = None


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2.0) ** 2
    return 2.0 * EARTH_RADIUS_M * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def estimate_detection_location(
    *,
    uav_lat: Optional[float],
    uav_lon: Optional[float],
    alt_agl_m: Optional[float],
    heading_deg: Optional[float],
    tilt_deg: Optional[float],
    pixel_cx_norm: float,
    pixel_cy_norm: float,
    hfov_deg: float = 62.0,
    vfov_deg: float = 48.0,
    gps_hdop: Optional[float] = None,
) -> LocationEstimate:
    """
    Flat-ground assumption: projects normalized frame center (0..1, 0..1) onto a flat
    ground plane at `alt_agl_m` below the UAV.
    `tilt_deg` is pitch downward from horizon (90.0 = straight-down nadir).
    Returns estimated=False if any required pose input is missing or invalid.
    """
    if uav_lat is None or uav_lon is None:
        return LocationEstimate(False, None, None, None, "not estimated", "No UAV GPS fix")
    if alt_agl_m is None or alt_agl_m <= 0.0:
        return LocationEstimate(False, None, None, None, "not estimated", "Altitude AGL unavailable")
    if heading_deg is None or tilt_deg is None:
        return LocationEstimate(False, None, None, None, "not estimated", "Heading or camera tilt unavailable")

    # Angular offsets from optical axis (right is +dx, up is +dy)
    dx_norm = pixel_cx_norm - 0.5
    dy_norm = 0.5 - pixel_cy_norm

    az_offset_rad = math.radians(dx_norm * hfov_deg)
    el_offset_rad = math.radians(dy_norm * vfov_deg)

    # Depression angle from horizon
    depression_rad = math.radians(tilt_deg) - el_offset_rad
    if depression_rad <= math.radians(5.0):
        return LocationEstimate(False, None, None, None, "not estimated", "Ray above horizon")

    ground_range_m = alt_agl_m / math.tan(depression_rad)
    lateral_m = ground_range_m * math.tan(az_offset_rad)

    # Convert body-frame (forward=ground_range_m, right=lateral_m) to North/East
    hdg_rad = math.radians(heading_deg)
    north_m = ground_range_m * math.cos(hdg_rad) - lateral_m * math.sin(hdg_rad)
    east_m = ground_range_m * math.sin(hdg_rad) + lateral_m * math.cos(hdg_rad)

    dlat = math.degrees(north_m / EARTH_RADIUS_M)
    dlon = math.degrees(east_m / (EARTH_RADIUS_M * max(0.01, math.cos(math.radians(uav_lat)))))

    # Uncertainty: base GPS error + altitude/angle projection error
    gps_err = (gps_hdop * 2.5) if (gps_hdop is not None and gps_hdop > 0) else 5.0
    proj_err = 0.12 * math.hypot(north_m, east_m) + 0.05 * alt_agl_m
    uncertainty_m = round(gps_err + proj_err, 1)

    return LocationEstimate(
        estimated=True,
        lat=round(uav_lat + dlat, 6),
        lon=round(uav_lon + dlon, 6),
        uncertainty_m=uncertainty_m,
        method="flat_ground_projection",
        reason=None,
    )
