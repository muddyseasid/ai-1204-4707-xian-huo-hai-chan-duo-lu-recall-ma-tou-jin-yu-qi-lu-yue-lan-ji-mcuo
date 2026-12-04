"""M5 oxygen_fulfill 单元测试：活水充氧池库存、配送半径过滤与 TRAP-42 严格 Point-in-Time 防穿越特征。"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from seafood_recall_mesh.catch_query import CatchQueryRequest, CatchQueryService
from seafood_recall_mesh.core import HarborStore, load_policy_config
from seafood_recall_mesh.dual_retriever import DualRetrieverService
from seafood_recall_mesh.oxygen_fulfill import OxygenFulfillService


class TestOxygenFulfill(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1]
        self.tmp = tempfile.TemporaryDirectory()
        self.store = HarborStore(Path(self.tmp.name) / "oxygen_test.sqlite3")
        self.store.bootstrap_from_files(
            self.root / "sample_data" / "pier_seafood_catalog.json",
            self.root / "sample_data" / "moratorium_orders_initial.json",
        )
        self.policy = load_policy_config(self.root / "configs" / "harbor_policy.json")
        self.query_svc = CatchQueryService(self.policy)
        self.retriever = DualRetrieverService.from_catalog_file(
            self.root / "sample_data" / "pier_seafood_catalog.json",
            self.query_svc,
            self.policy,
        )
        self.fulfill = OxygenFulfillService(self.store, self.policy)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_trap42_pit_features_immune_to_future_log_mutations(self) -> None:
        """TRAP-42：按请求时刻严格 Point-in-Time 回溯历史成活率与点击率，修改未来数据绝不改变当前特征。"""
        lot_nd = self.retriever.get_lot("LOT-ND-002")
        lot_xp = self.retriever.get_lot("LOT-ND-012")
        assert lot_nd is not None and lot_xp is not None

        q = self.query_svc.normalize(
            CatchQueryRequest(
                raw_query="大黄鱼 活鲜",
                as_of="2026-06-15T08:00:00Z",
                max_delivery_km=750.0,
            )
        )
        before = self.fulfill.evaluate_candidates([lot_nd, lot_xp], q).verdict_by_lot()

        # 注入极端恶化的未来时刻（as_of + 1秒 与 次月）日志，验证当前 PIT 特征纹丝不动
        self.store.insert_survival_exposure_logs(
            [
                {
                    "lot_id": "LOT-ND-002",
                    "event_ts": "2026-06-15T08:00:01Z",
                    "position": 1,
                    "impressions": 2000,
                    "clicks": 1,
                    "dispatched_kg": 5000.0,
                    "survived_kg": 10.0,
                    "transit_loss_rate": 0.998,
                },
                {
                    "lot_id": "LOT-ND-012",
                    "event_ts": "2026-07-12T10:00:00Z",
                    "position": 1,
                    "impressions": 3000,
                    "clicks": 1500,
                    "dispatched_kg": 4000.0,
                    "survived_kg": 200.0,
                    "transit_loss_rate": 0.95,
                },
            ]
        )
        after = self.fulfill.evaluate_candidates([lot_nd, lot_xp], q).verdict_by_lot()

        for lid in ("LOT-ND-002", "LOT-ND-012"):
            f0 = before[lid].pit_features
            f1 = after[lid].pit_features
            self.assertEqual(f0.pit_log_count, f1.pit_log_count)
            self.assertEqual(f0.pit_latest_event_ts, f1.pit_latest_event_ts)
            self.assertEqual(f0.pit_survival_rate, f1.pit_survival_rate)
            self.assertEqual(f0.pit_raw_ctr, f1.pit_raw_ctr)
            self.assertEqual(f0.pit_avg_transit_loss, f1.pit_avg_transit_loss)
            self.assertLessEqual(f1.pit_latest_event_ts or "", "2026-06-15T08:00:00Z")

    def test_trap42_pit_exact_as_of_timestamp_included_but_plus_one_excluded(self) -> None:
        """TRAP-42：边界时刻 event_ts == as_of_ts 应计入特征，event_ts == as_of_ts + 1s 严禁渗入。"""
        lot_nd = self.retriever.get_lot("LOT-ND-002")
        assert lot_nd is not None
        q = self.query_svc.normalize(
            CatchQueryRequest(raw_query="大黄鱼", as_of="2026-06-15T08:00:00Z", max_delivery_km=750.0)
        )
        base_count = self.fulfill.evaluate_candidates([lot_nd], q).verdicts[0].pit_features.pit_log_count

        self.store.insert_survival_exposure_logs(
            [
                {
                    "lot_id": "LOT-ND-002",
                    "event_ts": "2026-06-15T08:00:00Z",
                    "position": 2,
                    "impressions": 50,
                    "clicks": 10,
                    "dispatched_kg": 100.0,
                    "survived_kg": 98.0,
                    "transit_loss_rate": 0.02,
                },
                {
                    "lot_id": "LOT-ND-002",
                    "event_ts": "2026-06-15T08:00:01Z",
                    "position": 2,
                    "impressions": 50,
                    "clicks": 10,
                    "dispatched_kg": 100.0,
                    "survived_kg": 10.0,
                    "transit_loss_rate": 0.90,
                },
            ]
        )
        updated = self.fulfill.evaluate_candidates([lot_nd], q).verdicts[0].pit_features
        self.assertEqual(updated.pit_log_count, base_count + 1)
        self.assertEqual(updated.pit_latest_event_ts, "2026-06-15T08:00:00Z")

    def test_low_oxygen_tank_rejected_with_reason_code(self) -> None:
        lot_shrimp = self.retriever.get_lot("LOT-QD-009")
        assert lot_shrimp is not None
        q = self.query_svc.normalize(
            CatchQueryRequest(
                raw_query="青岛 海捕对虾",
                as_of="2026-06-15T08:00:00Z",
                buyer_lat=36.0671,
                buyer_lon=120.3826,
                max_delivery_km=400.0,
            )
        )
        v = self.fulfill.evaluate_candidates([lot_shrimp], q).verdicts[0]
        self.assertFalse(v.fulfillable)
        self.assertIn("OXYGEN_LOW", v.reason_codes)

    def test_expired_tank_status_rejected(self) -> None:
        lot_mantis = self.retriever.get_lot("LOT-XS-011")
        assert lot_mantis is not None
        q = self.query_svc.normalize(
            CatchQueryRequest(
                raw_query="象山 皮皮虾",
                as_of="2026-06-15T08:00:00Z",
                buyer_lat=29.8683,
                buyer_lon=121.5440,
                max_delivery_km=300.0,
            )
        )
        v = self.fulfill.evaluate_candidates([lot_mantis], q).verdicts[0]
        self.assertFalse(v.fulfillable)
        self.assertIn("TANK_EXPIRED", v.reason_codes)

    def test_out_of_delivery_radius_and_endurance_rejected(self) -> None:
        lot_beihai = self.retriever.get_lot("LOT-BH-006")
        assert lot_beihai is not None
        q = self.query_svc.normalize(
            CatchQueryRequest(
                raw_query="东星斑",
                as_of="2026-06-15T08:00:00Z",
                buyer_lat=39.9042,
                buyer_lon=116.4074,
                max_delivery_km=500.0,
            )
        )
        v = self.fulfill.evaluate_candidates([lot_beihai], q).verdicts[0]
        self.assertFalse(v.fulfillable)
        self.assertIn("OUT_OF_RADIUS", v.reason_codes)
        self.assertGreater(v.distance_km, 1500.0)

    def test_update_tank_stock_propagates_stock_digest_and_rejects_shortage(self) -> None:
        lot_xp = self.retriever.get_lot("LOT-ND-012")
        assert lot_xp is not None
        q = self.query_svc.normalize(
            CatchQueryRequest(
                raw_query="大黄鱼",
                as_of="2026-06-15T08:00:00Z",
                max_delivery_km=750.0,
                min_order_kg=10.0,
            )
        )
        self.assertTrue(self.fulfill.evaluate_candidates([lot_xp], q).verdicts[0].fulfillable)
        before_digest = self.store.get_state_digests()["stock_digest"]

        upd = self.fulfill.update_tank_stock(
            {
                "tank_id": "TANK-ND-M5",
                "lot_id": "LOT-ND-012",
                "available_kg": 3.0,
                "oxygen_mg_l": 5.0,
                "water_temp_c": 17.0,
                "reading_ts": "2026-06-15T07:30:00Z",
                "tank_status": "degraded",
            }
        )
        self.assertNotEqual(before_digest, upd["state_digests"]["stock_digest"])
        v_after = self.fulfill.evaluate_candidates([lot_xp], q).verdicts[0]
        self.assertFalse(v_after.fulfillable)
        self.assertIn("TANK_DEGRADED", v_after.reason_codes)
        self.assertIn("OXYGEN_LOW", v_after.reason_codes)
        self.assertIn("STOCK_SHORTAGE", v_after.reason_codes)
        # 审计证据记录了实际采用的探头读数采集时刻
        self.assertEqual(v_after.reading_evidence.reading_ts, "2026-06-15T07:30:00Z")


if __name__ == "__main__":
    unittest.main()
