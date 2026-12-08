import os
import tempfile
import unittest
import numpy as np

from ai.detector import PersonDetector, RGBPersonDetection
from ai.fusion import fuse_evidence
from ai.severity import classify_detection
from ai.thermal_processor import PersistenceTracker, extract_blobs
from backend.geo_estimator import estimate_detection_location, haversine_m
from backend.storage import MissionStorage
from config import AIConfig, CalibrationConfig


class TestSeverityRules(unittest.TestCase):
    def test_critical_requires_rgb_thermal_and_cue(self):
        res = classify_detection(
            has_rgb_person=True,
            rgb_above_threshold=True,
            has_thermal_blob=True,
            thermal_in_filter=True,
            is_persistent=True,
            has_posture_or_stillness_cue=True,
        )
        self.assertEqual(res.severity, "Critical")
        self.assertEqual(res.category, "Possible survivor, verify immediately")

    def test_high_without_posture_or_stillness(self):
        res = classify_detection(
            has_rgb_person=True,
            rgb_above_threshold=True,
            has_thermal_blob=True,
            thermal_in_filter=True,
            is_persistent=False,
            has_posture_or_stillness_cue=False,
        )
        self.assertEqual(res.severity, "High")
        self.assertEqual(res.category, "Strong potential human detection")

    def test_medium_persistent_thermal_no_rgb(self):
        res = classify_detection(
            has_rgb_person=False,
            rgb_above_threshold=False,
            has_thermal_blob=True,
            thermal_in_filter=True,
            is_persistent=True,
            has_posture_or_stillness_cue=False,
        )
        self.assertEqual(res.severity, "Medium")
        self.assertEqual(res.category, "Unverified thermal signature")

    def test_low_transient_single_frame_or_out_of_filter(self):
        transient = classify_detection(
            has_rgb_person=False,
            rgb_above_threshold=False,
            has_thermal_blob=True,
            thermal_in_filter=True,
            is_persistent=False,
            has_posture_or_stillness_cue=False,
        )
        self.assertEqual(transient.severity, "Low")
        self.assertEqual(transient.category, "Thermal anomaly, investigate")

        out_of_filter = classify_detection(
            has_rgb_person=False,
            rgb_above_threshold=False,
            has_thermal_blob=True,
            thermal_in_filter=False,
            is_persistent=True,
            has_posture_or_stillness_cue=False,
        )
        self.assertEqual(out_of_filter.severity, "Low")


class TestThermalClusteringAndPersistence(unittest.TestCase):
    def test_connected_component_clustering_on_8x8_grid(self):
        grid = np.full((8, 8), 25.5, dtype=np.float32)
        # 2x2 blob inside human filter [29.5, 42.0]
        grid[2, 3] = 33.0
        grid[2, 4] = 35.0
        grid[3, 3] = 32.0
        grid[3, 4] = 34.0
        # Separate single hot out-of-filter cell (> 42.0)
        grid[6, 6] = 55.0

        blobs = extract_blobs(grid, temp_min_c=29.5, temp_max_c=42.0, min_cells=1)
        in_filter = [b for b in blobs if b.in_filter]
        out_filter = [b for b in blobs if not b.in_filter]

        self.assertEqual(len(in_filter), 1)
        self.assertEqual(in_filter[0].size, 4)
        self.assertEqual(in_filter[0].peak_c, 35.0)
        self.assertAlmostEqual(in_filter[0].mean_c, 33.5, places=2)

        self.assertEqual(len(out_filter), 1)
        self.assertEqual(out_filter[0].peak_c, 55.0)

    def test_persistence_window_distinguishes_transient_spike(self):
        grid = np.full((8, 8), 26.0, dtype=np.float32)
        grid[4, 4] = 32.0

        tracker = PersistenceTracker(window_s=2.0, min_frames=4)
        # Frame 1: transient spike
        b1 = tracker.update(extract_blobs(grid, 29.5, 42.0), timestamp_s=10.0)
        self.assertFalse(b1[0].is_persistent)

        # Frames 2..4 within 2s at same location
        tracker.update(extract_blobs(grid, 29.5, 42.0), timestamp_s=10.2)
        tracker.update(extract_blobs(grid, 29.5, 42.0), timestamp_s=10.4)
        b4 = tracker.update(extract_blobs(grid, 29.5, 42.0), timestamp_s=10.6)
        self.assertTrue(b4[0].is_persistent)
        self.assertTrue(b4[0].is_still)


class TestGeoEstimator(unittest.TestCase):
    def test_nadir_center_pixel_matches_uav_position(self):
        est = estimate_detection_location(
            uav_lat=16.706451,
            uav_lon=81.071665,
            alt_agl_m=50.0,
            heading_deg=0.0,
            tilt_deg=90.0,
            pixel_cx_norm=0.5,
            pixel_cy_norm=0.5,
        )
        self.assertTrue(est.estimated)
        self.assertAlmostEqual(est.lat, 16.706451, places=5)
        self.assertAlmostEqual(est.lon, 81.071665, places=5)
        self.assertGreater(est.uncertainty_m, 0.0)

    def test_forward_offset_heading_north(self):
        # 50m AGL, 45 deg pitch down, center pixel -> ~50m North of UAV
        est = estimate_detection_location(
            uav_lat=16.706451,
            uav_lon=81.071665,
            alt_agl_m=50.0,
            heading_deg=0.0,
            tilt_deg=45.0,
            pixel_cx_norm=0.5,
            pixel_cy_norm=0.5,
        )
        self.assertTrue(est.estimated)
        dist = haversine_m(16.706451, 81.071665, est.lat, est.lon)
        self.assertAlmostEqual(dist, 50.0, delta=1.5)
        self.assertGreater(est.lat, 16.706451)

    def test_missing_altitude_returns_not_estimated(self):
        est = estimate_detection_location(
            uav_lat=16.706451,
            uav_lon=81.071665,
            alt_agl_m=None,
            heading_deg=0.0,
            tilt_deg=90.0,
            pixel_cx_norm=0.5,
            pixel_cy_norm=0.5,
        )
        self.assertFalse(est.estimated)
        self.assertIsNone(est.lat)
        self.assertEqual(est.method, "not estimated")


class TestStorageAndRegression(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test.db")
        self.snap_dir = os.path.join(self.tmp.name, "snaps")
        self.store = MissionStorage(db_path=self.db_path, snapshots_dir=self.snap_dir)
        self.store.create_mission("M-001", "Test Mission")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_status_transitions_require_notes_when_mandated(self):
        self.store.upsert_detection(
            mission_id="M-001",
            detection_id="AT-0001",
            ts_utc="2026-12-05T16:00:00.000Z",
            lat=16.7065,
            lon=81.0717,
            uncertainty_m=10.0,
            location_status="estimated",
            location_reason=None,
            temp_c=35.0,
            temp_basis="peak",
            severity="High",
            category="Strong potential human detection",
            rule="test",
            evidence={"combined_score": 0.85},
        )
        with self.assertRaises(ValueError):
            self.store.transition_alert("AT-0001", "Dismissed", operator="Op1", note="")

        self.store.transition_alert("AT-0001", "Resolved", operator="Op1", note="Verified safe")
        with self.assertRaises(ValueError):
            self.store.transition_alert("AT-0001", "New", operator="Op1", note="")

        reopened = self.store.transition_alert("AT-0001", "New", operator="Op1", note="Re-sighted")
        self.assertEqual(reopened["status"], "New")

    def test_distant_detections_do_not_merge(self):
        self.store.upsert_detection(
            mission_id="M-001",
            detection_id="AT-0001",
            ts_utc="2026-12-05T16:00:00.000Z",
            lat=16.7065,
            lon=81.0717,
            uncertainty_m=8.0,
            location_status="estimated",
            location_reason=None,
            temp_c=35.0,
            temp_basis="peak",
            severity="High",
            category="Strong potential human detection",
            rule="test",
            evidence={},
            merge_radius_m=15.0,
            merge_window_s=30.0,
        )
        # ~111m North -> should NOT merge
        self.store.upsert_detection(
            mission_id="M-001",
            detection_id="AT-0002",
            ts_utc="2026-12-05T16:00:10.000Z",
            lat=16.7075,
            lon=81.0717,
            uncertainty_m=8.0,
            location_status="estimated",
            location_reason=None,
            temp_c=36.0,
            temp_basis="peak",
            severity="High",
            category="Strong potential human detection",
            rule="test",
            evidence={},
            merge_radius_m=15.0,
            merge_window_s=30.0,
        )
        alerts = self.store.get_alerts("M-001")
        self.assertEqual(len(alerts), 2)

    def test_screenshot_regression_transient_32c_and_missing_gps_and_no_model(self):
        # 1. Model fails to load -> thermal-only mode
        det = PersonDetector(model_path="nonexistent_model_12345.pt")
        loaded = det.load()
        self.assertFalse(loaded)
        self.assertEqual(det.status_dict()["mode"], "THERMAL_ONLY")

        # 2. Ambient 25-27C grid with a single transient 32.0C frame
        grid = np.full((8, 8), 26.1, dtype=np.float32)
        grid[3, 3] = 32.0
        tracker = PersistenceTracker(window_s=2.0, min_frames=4)
        blobs = tracker.update(extract_blobs(grid, 29.5, 42.0), timestamp_s=100.0)
        fused = fuse_evidence([], blobs, CalibrationConfig(), AIConfig())

        self.assertEqual(len(fused), 1)
        # Must NOT be THERMAL_HUMAN_SIGNATURE; transient single-frame is Low
        self.assertNotEqual(fused[0]["label"], "THERMAL_HUMAN_SIGNATURE")
        self.assertEqual(fused[0]["severity"], "Low")
        self.assertEqual(fused[0]["category"], "Thermal anomaly, investigate")

        # 3. Missing UAV GPS -> stored without coordinates ("not estimated")
        est = estimate_detection_location(
            uav_lat=None,
            uav_lon=None,
            alt_agl_m=None,
            heading_deg=None,
            tilt_deg=None,
            pixel_cx_norm=0.5,
            pixel_cy_norm=0.5,
        )
        saved = self.store.upsert_detection(
            mission_id="M-001",
            detection_id="AT-REGR-1",
            ts_utc="2026-12-05T16:22:28.000Z",
            lat=est.lat,
            lon=est.lon,
            uncertainty_m=est.uncertainty_m,
            location_status=est.method,
            location_reason=est.reason,
            temp_c=fused[0]["peakTemp"],
            temp_basis="peak",
            severity=fused[0]["severity"],
            category=fused[0]["category"],
            rule=fused[0]["rule"],
            evidence=fused[0]["evidence"],
        )
        self.assertIsNone(saved["lat"])
        self.assertIsNone(saved["lon"])
        self.assertEqual(saved["location_status"], "not estimated")


if __name__ == "__main__":
    unittest.main()
