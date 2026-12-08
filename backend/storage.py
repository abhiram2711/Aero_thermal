"""
Durable SQLite + snapshot storage for missions, 1 Hz telemetry, alerts,
operator action history, timeline events, replay, and exports (CSV, GeoJSON, ZIP).
"""

import csv
import io
import json
import os
import sqlite3
import threading
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from backend.geo_estimator import haversine_m

VALID_STATUSES = ("New", "Acknowledged", "Investigating", "Resolved", "Dismissed")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class MissionStorage:
    def __init__(self, db_path: str = "data/missions.db", snapshots_dir: str = "data/snapshots") -> None:
        self.db_path = db_path
        self.snapshots_dir = snapshots_dir
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        os.makedirs(snapshots_dir, exist_ok=True)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self.conn.cursor()
            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS missions (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    started_at_utc TEXT NOT NULL,
                    ended_at_utc TEXT
                );
                CREATE TABLE IF NOT EXISTS telemetry (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mission_id TEXT NOT NULL,
                    ts_utc TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS alerts (
                    detection_id TEXT PRIMARY KEY,
                    mission_id TEXT NOT NULL,
                    ts_utc TEXT NOT NULL,
                    last_seen_utc TEXT NOT NULL,
                    lat REAL,
                    lon REAL,
                    uncertainty_m REAL,
                    location_status TEXT NOT NULL,
                    location_reason TEXT,
                    temp_c REAL,
                    temp_basis TEXT,
                    severity TEXT NOT NULL,
                    category TEXT NOT NULL,
                    rule TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    sighting_count INTEGER NOT NULL DEFAULT 1,
                    rgb_snapshot TEXT,
                    thermal_snapshot TEXT,
                    operator_feedback TEXT
                );
                CREATE TABLE IF NOT EXISTS alert_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    detection_id TEXT NOT NULL,
                    ts_utc TEXT NOT NULL,
                    operator TEXT NOT NULL,
                    prev_status TEXT,
                    new_status TEXT NOT NULL,
                    note TEXT
                );
                CREATE TABLE IF NOT EXISTS timeline_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mission_id TEXT NOT NULL,
                    ts_utc TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    severity TEXT,
                    title TEXT NOT NULL,
                    detection_id TEXT
                );
                """
            )
            self.conn.commit()

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def create_mission(self, mission_id: str, name: str) -> str:
        ts = utc_now_iso()
        with self._lock:
            self.conn.execute(
                "INSERT OR IGNORE INTO missions (id, name, started_at_utc) VALUES (?, ?, ?)",
                (mission_id, name, ts),
            )
            self.conn.commit()
        self.add_timeline_event(mission_id, "mission_start", "Low", f"Mission started: {name}", None)
        return mission_id

    def list_missions(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute("SELECT * FROM missions ORDER BY started_at_utc DESC").fetchall()
            return [dict(r) for r in rows]

    def next_detection_seq(self) -> int:
        with self._lock:
            row = self.conn.execute("SELECT COUNT(*) AS cnt FROM alerts").fetchone()
            return int(row["cnt"]) if row else 0

    def record_telemetry(self, mission_id: str, payload: Dict[str, Any], ts_utc: Optional[str] = None) -> None:
        ts = ts_utc or utc_now_iso()
        with self._lock:
            self.conn.execute(
                "INSERT INTO telemetry (mission_id, ts_utc, payload_json) VALUES (?, ?, ?)",
                (mission_id, ts, json.dumps(payload)),
            )
            self.conn.commit()

    def get_mission_telemetry(self, mission_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT ts_utc, payload_json FROM telemetry WHERE mission_id = ? ORDER BY id ASC",
                (mission_id,),
            ).fetchall()
            out = []
            for r in rows:
                d = json.loads(r["payload_json"])
                d["ts_utc"] = r["ts_utc"]
                out.append(d)
            return out

    def add_timeline_event(
        self,
        mission_id: str,
        event_type: str,
        severity: Optional[str],
        title: str,
        detection_id: Optional[str] = None,
        ts_utc: Optional[str] = None,
    ) -> None:
        ts = ts_utc or utc_now_iso()
        with self._lock:
            self.conn.execute(
                "INSERT INTO timeline_events (mission_id, ts_utc, event_type, severity, title, detection_id) VALUES (?, ?, ?, ?, ?, ?)",
                (mission_id, ts, event_type, severity, title, detection_id),
            )
            self.conn.commit()

    def get_timeline(self, mission_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM timeline_events WHERE mission_id = ? ORDER BY id DESC LIMIT 200",
                (mission_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def upsert_detection(
        self,
        *,
        mission_id: str,
        detection_id: str,
        ts_utc: str,
        lat: Optional[float],
        lon: Optional[float],
        uncertainty_m: Optional[float],
        location_status: str,
        location_reason: Optional[str],
        temp_c: Optional[float],
        temp_basis: Optional[str],
        severity: str,
        category: str,
        rule: str,
        evidence: Dict[str, Any],
        rgb_snapshot: Optional[str] = None,
        thermal_snapshot: Optional[str] = None,
        merge_radius_m: float = 15.0,
        merge_window_s: float = 30.0,
    ) -> Dict[str, Any]:
        """
        Insert a new alert or merge into an existing nearby alert within merge_radius_m and merge_window_s.
        """
        with self._lock:
            if lat is not None and lon is not None:
                candidates = self.conn.execute(
                    "SELECT * FROM alerts WHERE mission_id = ? AND lat IS NOT NULL AND lon IS NOT NULL AND status NOT IN ('Resolved', 'Dismissed')",
                    (mission_id,),
                ).fetchall()
                now_dt = datetime.fromisoformat(ts_utc.replace("Z", "+00:00"))
                for c in candidates:
                    last_dt = datetime.fromisoformat(c["last_seen_utc"].replace("Z", "+00:00"))
                    if (now_dt - last_dt).total_seconds() <= merge_window_s:
                        dist = haversine_m(lat, lon, c["lat"], c["lon"])
                        if dist <= merge_radius_m:
                            new_count = c["sighting_count"] + 1
                            self.conn.execute(
                                "UPDATE alerts SET last_seen_utc = ?, sighting_count = ?, temp_c = COALESCE(?, temp_c) WHERE detection_id = ?",
                                (ts_utc, new_count, temp_c, c["detection_id"]),
                            )
                            self.conn.execute(
                                "INSERT INTO alert_history (detection_id, ts_utc, operator, prev_status, new_status, note) VALUES (?, ?, ?, ?, ?, ?)",
                                (
                                    c["detection_id"],
                                    ts_utc,
                                    "SYSTEM",
                                    c["status"],
                                    c["status"],
                                    f"Merged sighting #{new_count} (temp={temp_c}°C, dist={dist:.1f}m)",
                                ),
                            )
                            self.conn.commit()
                            return self._get_alert_unlocked(c["detection_id"])

            self.conn.execute(
                """
                INSERT INTO alerts (
                    detection_id, mission_id, ts_utc, last_seen_utc,
                    lat, lon, uncertainty_m, location_status, location_reason,
                    temp_c, temp_basis, severity, category, rule, evidence_json,
                    status, sighting_count, rgb_snapshot, thermal_snapshot
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'New', 1, ?, ?)
                """,
                (
                    detection_id,
                    mission_id,
                    ts_utc,
                    ts_utc,
                    lat,
                    lon,
                    uncertainty_m,
                    location_status,
                    location_reason,
                    temp_c,
                    temp_basis,
                    severity,
                    category,
                    rule,
                    json.dumps(evidence),
                    rgb_snapshot,
                    thermal_snapshot,
                ),
            )
            self.conn.execute(
                "INSERT INTO alert_history (detection_id, ts_utc, operator, prev_status, new_status, note) VALUES (?, ?, ?, NULL, 'New', ?)",
                (detection_id, ts_utc, "SYSTEM", f"Created: {category}"),
            )
            self.conn.execute(
                "INSERT INTO timeline_events (mission_id, ts_utc, event_type, severity, title, detection_id) VALUES (?, ?, 'detection', ?, ?, ?)",
                (mission_id, ts_utc, severity, f"[{severity}] {category}", detection_id),
            )
            self.conn.commit()
            return self._get_alert_unlocked(detection_id)

    def _get_alert_unlocked(self, detection_id: str) -> Dict[str, Any]:
        row = self.conn.execute("SELECT * FROM alerts WHERE detection_id = ?", (detection_id,)).fetchone()
        if not row:
            return {}
        d = dict(row)
        d["evidence"] = json.loads(d.pop("evidence_json"))
        hist = self.conn.execute(
            "SELECT * FROM alert_history WHERE detection_id = ? ORDER BY id ASC", (detection_id,)
        ).fetchall()
        d["history"] = [dict(h) for h in hist]
        return d

    def get_alerts(self, mission_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT detection_id FROM alerts WHERE mission_id = ? ORDER BY ts_utc DESC",
                (mission_id,),
            ).fetchall()
            return [self._get_alert_unlocked(r["detection_id"]) for r in rows]

    def transition_alert(
        self,
        detection_id: str,
        new_status: str,
        operator: str = "Operator",
        note: str = "",
        feedback: Optional[str] = None,
    ) -> Dict[str, Any]:
        if new_status not in VALID_STATUSES:
            raise ValueError(f"Invalid status: {new_status}")

        with self._lock:
            row = self.conn.execute("SELECT * FROM alerts WHERE detection_id = ?", (detection_id,)).fetchone()
            if not row:
                raise KeyError(f"Detection not found: {detection_id}")

            prev_status = row["status"]
            clean_note = (note or "").strip()

            if new_status == "Dismissed" and not clean_note:
                raise ValueError("Dismissing a detection requires a reason note.")
            if prev_status == "Resolved" and new_status == "New" and not clean_note:
                raise ValueError("Reopening a Resolved detection to New requires an explanatory note.")

            ts = utc_now_iso()
            self.conn.execute(
                "UPDATE alerts SET status = ?, operator_feedback = COALESCE(?, operator_feedback) WHERE detection_id = ?",
                (new_status, feedback, detection_id),
            )
            self.conn.execute(
                "INSERT INTO alert_history (detection_id, ts_utc, operator, prev_status, new_status, note) VALUES (?, ?, ?, ?, ?, ?)",
                (detection_id, ts, operator, prev_status, new_status, clean_note),
            )
            self.conn.execute(
                "INSERT INTO timeline_events (mission_id, ts_utc, event_type, severity, title, detection_id) VALUES (?, ?, 'status_change', ?, ?, ?)",
                (row["mission_id"], ts, row["severity"], f"{detection_id}: {prev_status} -> {new_status}", detection_id),
            )
            self.conn.commit()
            return self._get_alert_unlocked(detection_id)

    def export_detections_csv(self, mission_id: str) -> str:
        alerts = self.get_alerts(mission_id)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "detection_id",
                "ts_utc",
                "last_seen_utc",
                "severity",
                "category",
                "status",
                "lat",
                "lon",
                "uncertainty_m",
                "location_status",
                "temp_c",
                "temp_basis",
                "combined_score",
                "sighting_count",
            ]
        )
        for a in alerts:
            writer.writerow(
                [
                    a["detection_id"],
                    a["ts_utc"],
                    a["last_seen_utc"],
                    a["severity"],
                    a["category"],
                    a["status"],
                    a["lat"] if a["lat"] is not None else "",
                    a["lon"] if a["lon"] is not None else "",
                    a["uncertainty_m"] if a["uncertainty_m"] is not None else "",
                    a["location_status"],
                    a["temp_c"] if a["temp_c"] is not None else "",
                    a["temp_basis"] or "",
                    a["evidence"].get("combined_score", ""),
                    a["sighting_count"],
                ]
            )
        return buf.getvalue()

    def export_geojson(self, mission_id: str) -> Dict[str, Any]:
        alerts = self.get_alerts(mission_id)
        telemetry = self.get_mission_telemetry(mission_id)
        features: List[Dict[str, Any]] = []

        path_coords = [
            [t["uav"]["lon"], t["uav"]["lat"]]
            for t in telemetry
            if t.get("uav") and t["uav"].get("lat") is not None and t["uav"].get("lon") is not None
        ]
        if len(path_coords) >= 2:
            features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": path_coords},
                    "properties": {"type": "uav_flight_path", "mission_id": mission_id},
                }
            )

        for a in alerts:
            if a["lat"] is not None and a["lon"] is not None:
                features.append(
                    {
                        "type": "Feature",
                        "geometry": {"type": "Point", "coordinates": [a["lon"], a["lat"]]},
                        "properties": {
                            "detection_id": a["detection_id"],
                            "severity": a["severity"],
                            "category": a["category"],
                            "status": a["status"],
                            "temp_c": a["temp_c"],
                            "ts_utc": a["ts_utc"],
                        },
                    }
                )
        return {"type": "FeatureCollection", "features": features}

    def export_zip_bytes(self, mission_id: str) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("detections.csv", self.export_detections_csv(mission_id))
            zf.writestr("mission.geojson", json.dumps(self.export_geojson(mission_id), indent=2))
            alerts = self.get_alerts(mission_id)
            for a in alerts:
                for key in ("rgb_snapshot", "thermal_snapshot"):
                    path = a.get(key)
                    if path and os.path.isfile(path):
                        zf.write(path, arcname=os.path.join("snapshots", os.path.basename(path)))
        return buf.getvalue()
