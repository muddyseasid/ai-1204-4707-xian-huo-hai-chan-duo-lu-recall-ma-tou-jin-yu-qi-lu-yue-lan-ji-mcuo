"""探头读数时序、严格 PIT 选读、时效/适温风险分级、补报定点失效与审计留痕测试。

覆盖新增陷阱：
- TRAP-58：池况读数超过时效阈值时不再无条件沿用旧读数，按履约风险分级（降级排位或拒绝）。
- TRAP-59：水温偏离暂养适温区间时调整召回资格/排位，硬超限直接拒绝。
- TRAP-60：严格 Point-in-Time 选读，晚于查询时刻采集的补报读数不改变当时裁决。
- TRAP-61：池况补报仅使引用受影响货批的召回缓存定点失效，其它货批缓存保持命中。
- TRAP-62：改判后审计单可查到实际采用的探头读数证据。
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from seafood_recall_mesh.catch_query import CatchQueryRequest, CatchQueryService
from seafood_recall_mesh.core import HarborStore, load_policy_config
from seafood_recall_mesh.debiased_fusion.service import DebiasedFusionService
from seafood_recall_mesh.dual_retriever import DualRetrieverService
from seafood_recall_mesh.harbor_evidence import HarborEvidenceService
from seafood_recall_mesh.moratorium_fence.service import MoratoriumFenceService
from seafood_recall_mesh.oxygen_fulfill import OxygenFulfillService
from seafood_recall_mesh.score_calibrator.service import ScoreCalibratorService


AS_OF = "2026-06-15T08:00:00Z"


class TestTankReadingPitAndRisk(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1]
        self.tmp = tempfile.TemporaryDirectory()
        self.store = HarborStore(Path(self.tmp.name) / "reading_test.sqlite3")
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

    def _query(self, raw: str = "大黄鱼", **kw):
        params = {"raw_query": raw, "as_of": AS_OF, "max_delivery_km": 750.0}
        params.update(kw)
        return self.query_svc.normalize(CatchQueryRequest(**params))

    # TRAP-58 -----------------------------------------------------------------
    def test_trap58_stale_reading_demotes_but_keeps_near_range_supply(self) -> None:
        """读数超时效但池况本身健康：不整池下架，保留资格并降权（demoted），近程供给不断。"""
        lot = self.retriever.get_lot("LOT-ND-002")
        assert lot is not None
        # 最新一笔读数停留在 06-15 07:15，查询时刻推迟到次日 06:00（滞后约 22.75h > 18h 阈值）
        q = self._query(as_of="2026-06-16T06:00:00Z")
        v = self.fulfill.evaluate_candidates([lot], q).verdicts[0]
        self.assertTrue(v.fulfillable)
        self.assertEqual(v.risk_level, "demoted")
        self.assertIn("TANK_READING_STALE", v.reason_codes)
        self.assertLess(v.risk_factor, 1.0)
        self.assertTrue(v.reading_evidence.is_stale)
        self.assertGreater(v.reading_evidence.age_seconds, 18 * 3600)
        # 续航被折减但仍在可承诺范围
        self.assertLess(v.risk_adjusted_endurance_hours, lot.endurance_hours)

    def test_trap58_no_pit_reading_rejects_instead_of_blindly_reusing_old_value(self) -> None:
        """所有读数都晚于查询时刻时，无 PIT 读数可用，保守拒绝而非沿用未来/旧读数放行。"""
        lot = self.retriever.get_lot("LOT-ND-002")
        assert lot is not None
        # 历史时刻查询，目录读数（06-15 早晨）对该时刻尚不存在
        q_old = self._query(as_of="2026-06-10T08:00:00Z")
        v = self.fulfill.evaluate_candidates([lot], q_old).verdicts[0]
        self.assertFalse(v.fulfillable)
        self.assertIn("TANK_READING_UNAVAILABLE", v.reason_codes)
        self.assertFalse(v.reading_evidence.reading_available)
        self.assertEqual(v.risk_level, "rejected")

    # TRAP-59 -----------------------------------------------------------------
    def test_trap59_water_temp_out_of_range_demotes_ranking(self) -> None:
        """水温偏离适温区间但未硬超限：保留召回资格，排位降权。"""
        lot = self.retriever.get_lot("LOT-ND-002")
        assert lot is not None
        q = self._query()
        self.fulfill.update_tank_stock(
            {
                "tank_id": "TANK-ND-B2",
                "lot_id": "LOT-ND-002",
                "available_kg": 420.0,
                "oxygen_mg_l": 7.4,
                "water_temp_c": 21.5,  # 适温上限 20，硬上限 24
                "tank_status": "active",
                "reading_ts": "2026-06-15T07:30:00Z",
            }
        )
        v = self.fulfill.evaluate_candidates([lot], q).verdicts[0]
        self.assertTrue(v.fulfillable)
        self.assertEqual(v.risk_level, "demoted")
        self.assertIn("WATER_TEMP_OUT_OF_RANGE", v.reason_codes)
        self.assertFalse(v.reading_evidence.temp_in_range)
        self.assertAlmostEqual(v.reading_evidence.temp_deviation_c, 1.5, places=3)
        self.assertLess(v.risk_factor, 1.0)

    def test_trap59_water_temp_hard_limit_rejects(self) -> None:
        """水温越过硬上限：直接拒绝，避免放出撑不到送达的货。"""
        lot = self.retriever.get_lot("LOT-ND-002")
        assert lot is not None
        q = self._query()
        self.fulfill.update_tank_stock(
            {
                "tank_id": "TANK-ND-B2",
                "lot_id": "LOT-ND-002",
                "available_kg": 420.0,
                "oxygen_mg_l": 7.4,
                "water_temp_c": 25.0,  # > 硬上限 24
                "tank_status": "active",
                "reading_ts": "2026-06-15T07:30:00Z",
            }
        )
        v = self.fulfill.evaluate_candidates([lot], q).verdicts[0]
        self.assertFalse(v.fulfillable)
        self.assertIn("WATER_TEMP_HIGH", v.reason_codes)
        self.assertEqual(v.risk_level, "rejected")

    def test_trap59_healthy_reading_is_normal_full_factor(self) -> None:
        """新鲜且适温、溶氧充足的读数：normal，风险因子为 1，不做排位惩罚。"""
        lot = self.retriever.get_lot("LOT-ND-012")
        assert lot is not None
        q = self._query()
        v = self.fulfill.evaluate_candidates([lot], q).verdicts[0]
        self.assertTrue(v.fulfillable)
        self.assertEqual(v.risk_level, "normal")
        self.assertEqual(v.risk_factor, 1.0)
        self.assertTrue(v.reading_evidence.temp_in_range)
        self.assertFalse(v.reading_evidence.is_stale)

    # TRAP-60 -----------------------------------------------------------------
    def test_trap60_late_backfilled_reading_does_not_change_past_verdict(self) -> None:
        """晚于查询时刻采集的补报读数绝不改变该查询当时的 PIT 裁决。"""
        lot = self.retriever.get_lot("LOT-ND-002")
        assert lot is not None
        q = self._query()
        before = self.fulfill.evaluate_candidates([lot], q).verdicts[0]
        adopted_ts_before = before.reading_evidence.reading_ts

        # 补报一笔采集时刻晚于 as_of 的极端恶化读数
        self.fulfill.backfill_tank_reading(
            {
                "tank_id": "TANK-ND-B2",
                "lot_id": "LOT-ND-002",
                "reading_ts": "2026-06-15T09:30:00Z",  # as_of 08:00 之后
                "oxygen_mg_l": 3.0,
                "water_temp_c": 26.0,
                "tank_status": "active",
            }
        )
        after = self.fulfill.evaluate_candidates([lot], q).verdicts[0]
        # 当时裁决纹丝不动：仍采用旧读数，资格/风险等级一致
        self.assertEqual(after.reading_evidence.reading_ts, adopted_ts_before)
        self.assertEqual(after.fulfillable, before.fulfillable)
        self.assertEqual(after.risk_level, before.risk_level)
        self.assertEqual(after.reading_evidence.oxygen_mg_l, before.reading_evidence.oxygen_mg_l)

    def test_trap60_backfilled_past_reading_is_adopted_at_later_query(self) -> None:
        """补报的是历史读数时，对更晚的查询可见并参与 PIT 选读（取最近一笔）。"""
        lot = self.retriever.get_lot("LOT-ND-002")
        assert lot is not None
        self.fulfill.backfill_tank_reading(
            {
                "tank_id": "TANK-ND-B2",
                "lot_id": "LOT-ND-002",
                "reading_ts": "2026-06-15T07:45:00Z",  # 晚于目录 07:15、早于 as_of 08:00
                "oxygen_mg_l": 6.9,
                "water_temp_c": 18.0,
                "tank_status": "active",
            }
        )
        q = self._query()
        v = self.fulfill.evaluate_candidates([lot], q).verdicts[0]
        self.assertEqual(v.reading_evidence.reading_ts, "2026-06-15T07:45:00Z")
        self.assertAlmostEqual(v.reading_evidence.oxygen_mg_l, 6.9, places=3)
        self.assertTrue(v.reading_evidence.backfilled)

    # TRAP-61 -----------------------------------------------------------------
    def test_trap61_backfill_only_invalidates_affected_lot_cache(self) -> None:
        """补报只定点失效引用受影响货批的缓存；不含该货批的查询缓存保持 CACHE_HIT。"""
        calibrator = ScoreCalibratorService(self.policy)
        service = HarborEvidenceService(
            store=self.store,
            query_service=self.query_svc,
            retriever_service=self.retriever,
            calibrator_service=calibrator,
            fence_service=MoratoriumFenceService(self.store),
            fulfill_service=self.fulfill,
            fusion_service=DebiasedFusionService(self.store, calibrator, self.policy),
        )
        # 查询 A：大黄鱼（含 LOT-ND-002）
        req_yellow = {"raw_query": "大黄鱼", "as_of": AS_OF, "max_delivery_km": 750.0}
        env_a1 = service.execute_query(req_yellow)
        env_a2 = service.execute_query(req_yellow)
        self.assertEqual(env_a2.rerank_result["cache_status"], "CACHE_HIT")

        # 查询 B：梭子蟹（不含 LOT-ND-002）
        req_crab = {"raw_query": "梭子蟹", "as_of": AS_OF, "max_delivery_km": 750.0}
        env_b1 = service.execute_query(req_crab)
        env_b2 = service.execute_query(req_crab)
        self.assertEqual(env_b2.rerank_result["cache_status"], "CACHE_HIT")

        # 仅补报 LOT-ND-002 的读数
        self.fulfill.backfill_tank_reading(
            {
                "tank_id": "TANK-ND-B2",
                "lot_id": "LOT-ND-002",
                "reading_ts": "2026-06-15T07:50:00Z",
                "oxygen_mg_l": 7.0,
                "water_temp_c": 17.5,
                "tank_status": "active",
            }
        )
        env_a3 = service.execute_query(req_yellow)
        env_b3 = service.execute_query(req_crab)
        # 受影响查询失效重算；不受影响的梭子蟹查询依旧命中
        self.assertEqual(env_a3.rerank_result["cache_status"], "CACHE_INVALIDATED_VERSION_CHANGE")
        self.assertEqual(env_b3.rerank_result["cache_status"], "CACHE_HIT")

    # TRAP-62 -----------------------------------------------------------------
    def test_trap62_audit_receipt_records_adopted_reading_evidence(self) -> None:
        """改判后的审计单可查到该货批实际采用的探头读数与风险标记。"""
        from seafood_recall_mesh.harbor_evidence import HarborEvidenceService
        from seafood_recall_mesh.score_calibrator.service import ScoreCalibratorService
        from seafood_recall_mesh.moratorium_fence.service import MoratoriumFenceService
        from seafood_recall_mesh.debiased_fusion.service import DebiasedFusionService

        service = HarborEvidenceService(
            store=self.store,
            query_service=self.query_svc,
            retriever_service=self.retriever,
            calibrator_service=ScoreCalibratorService(self.policy),
            fence_service=MoratoriumFenceService(self.store),
            fulfill_service=self.fulfill,
            fusion_service=DebiasedFusionService(self.store, ScoreCalibratorService(self.policy), self.policy),
        )
        # 先把 LOT-ND-002 改成适温偏离
        self.fulfill.update_tank_stock(
            {
                "tank_id": "TANK-ND-B2",
                "lot_id": "LOT-ND-002",
                "available_kg": 420.0,
                "oxygen_mg_l": 7.4,
                "water_temp_c": 21.0,
                "tank_status": "active",
                "reading_ts": "2026-06-15T07:40:00Z",
            }
        )
        env = service.execute_query(
            {"raw_query": "大黄鱼", "as_of": AS_OF, "max_delivery_km": 750.0},
            use_cache=False,
        )
        receipt = env.audit_receipt.to_dict()
        evidence = {e["lot_id"]: e for e in receipt["tank_reading_evidence"]}
        self.assertIn("LOT-ND-002", evidence)
        ev = evidence["LOT-ND-002"]
        self.assertEqual(ev["reading_ts"], "2026-06-15T07:40:00Z")
        self.assertAlmostEqual(ev["water_temp_c"], 21.0, places=3)
        self.assertFalse(ev["temp_in_range"])
        self.assertEqual(ev["risk_level"], "demoted")
        # 审计单完整性校验仍然通过
        self.assertTrue(service.verify_receipt(receipt))


if __name__ == "__main__":
    unittest.main()
