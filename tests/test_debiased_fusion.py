"""M6 debiased_fusion 单元测试：TRAP-50 IPS 位置去偏、TRAP-43 全拦截防除零与 TRAP-54 版本缓存自动失效。"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from seafood_recall_mesh.catch_query import CatchQueryRequest, CatchQueryService
from seafood_recall_mesh.core import HarborStore, load_policy_config
from seafood_recall_mesh.debiased_fusion import DebiasedFusionService
from seafood_recall_mesh.dual_retriever import DualRetrieverService
from seafood_recall_mesh.moratorium_fence import MoratoriumFenceService
from seafood_recall_mesh.oxygen_fulfill import OxygenFulfillService
from seafood_recall_mesh.score_calibrator import ScoreCalibratorService


class TestDebiasedFusion(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1]
        self.tmp = tempfile.TemporaryDirectory()
        self.store = HarborStore(Path(self.tmp.name) / "fusion_test.sqlite3")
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
        self.calibrator = ScoreCalibratorService(self.policy)
        self.fence = MoratoriumFenceService(self.store)
        self.fulfill = OxygenFulfillService(self.store, self.policy)
        self.fusion = DebiasedFusionService(self.store, self.calibrator, self.policy)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def _run_stages(self, req: CatchQueryRequest, use_cache: bool = True):
        q = self.query_svc.normalize(req)
        if use_cache:
            cached, c_status = self.fusion.lookup_cache(q)
            if cached is not None:
                return cached
        else:
            c_status = "CACHE_BYPASS"
        bundle = self.retriever.recall(q, limit=20)
        cal = self.calibrator.calibrate_bundle(bundle)
        lots_map = self.retriever.get_lots_map()
        cand_lots = [lots_map[c.lot_id] for c in cal.candidates if c.lot_id in lots_map]
        fence_rep = self.fence.evaluate_lots(cand_lots, q)
        ful_rep = self.fulfill.evaluate_candidates(cand_lots, q, fence_report=fence_rep)
        return self.fusion.rerank_and_cache(
            query=q,
            calibration=cal,
            fence=fence_rep,
            fulfillment=ful_rep,
            cache_status=c_status,
            relevant_lot_ids=req.relevant_lot_ids,
            use_cache=use_cache,
        )

    def test_trap50_ips_debiasing_promotes_low_slot_lot_over_top_slot_bias(self) -> None:
        """TRAP-50：IPS 位置去偏反例验证——低曝光位(8/9位)货批 LOT-ND-012 原始点击率略低于 1 位 LOT-ND-002，经去偏后反超。"""
        req = CatchQueryRequest(
            raw_query="大黄花 600-800g 活鲜",
            as_of="2026-06-15T08:00:00Z",
            max_delivery_km=750.0,
            min_order_kg=10.0,
            relevant_lot_ids=("LOT-ND-012", "LOT-ND-002"),
        )
        res = self._run_stages(req, use_cache=False)
        self.assertEqual(res.status_code, "OK")
        by_lot = {c.lot_id: c for c in res.ranked}
        self.assertIn("LOT-ND-012", by_lot)
        self.assertIn("LOT-ND-002", by_lot)
        # 原始未去偏点击率 LOT-ND-002 略高于 LOT-ND-012，但 IPS 去偏后 LOT-ND-012 显著胜出并排第 1
        self.assertGreater(by_lot["LOT-ND-002"].raw_pit_ctr, by_lot["LOT-ND-012"].raw_pit_ctr)
        self.assertGreater(by_lot["LOT-ND-012"].ips_debiased_ctr, by_lot["LOT-ND-002"].ips_debiased_ctr)
        self.assertEqual(res.ranked[0].lot_id, "LOT-ND-012")

    def test_trap43_all_moratorium_blocked_returns_explicit_status_code(self) -> None:
        """TRAP-43：全禁渔拦截查询不发生除零崩溃，返回 ALL_MORATORIUM_BLOCKED 与安全零指标。"""
        req = CatchQueryRequest(
            raw_query="舟山 野生大黄花 700g 只要海捕",
            as_of="2026-06-15T08:00:00Z",
            max_delivery_km=600.0,
            wild_only=True,
            relevant_lot_ids=(),
        )
        res = self._run_stages(req, use_cache=False)
        self.assertEqual(res.status_code, "ALL_MORATORIUM_BLOCKED")
        self.assertEqual(len(res.ranked), 0)
        self.assertEqual(res.metrics.metric_status, "EMPTY_RELEVANCE_SET")
        self.assertEqual(res.metrics.ndcg_at_k, 0.0)

    def test_trap43_empty_relevance_and_empty_ranking_metrics_safe(self) -> None:
        """TRAP-43：空相关集与空重排列表评测指标严防 0/0 崩溃并返回显式状态。"""
        empty_rel = self.fusion.compute_metrics(["LOT-ND-012", "LOT-ND-002"], [], k=5)
        self.assertEqual(empty_rel.metric_status, "EMPTY_RELEVANCE_SET")
        self.assertEqual(empty_rel.ndcg_at_k, 0.0)
        self.assertEqual(empty_rel.recall_at_k, 0.0)

        empty_rank = self.fusion.compute_metrics([], ["LOT-ND-012"], k=5)
        self.assertEqual(empty_rank.metric_status, "EMPTY_RANKING_LIST")
        self.assertEqual(empty_rank.precision_at_k, 0.0)
        self.assertEqual(empty_rank.mrr, 0.0)

        normal = self.fusion.compute_metrics(["LOT-ND-012", "LOT-ND-002"], ["LOT-ND-012"], k=5)
        self.assertEqual(normal.metric_status, "COMPUTED")
        self.assertAlmostEqual(normal.ndcg_at_k, 1.0, places=6)
        self.assertAlmostEqual(normal.mrr, 1.0, places=6)

    def test_trap54_cache_invalidated_after_moratorium_version_update(self) -> None:
        """TRAP-54：发布紧急赤潮禁渔令后版本摘要变更，自动拒绝陈旧召回缓存并重算拦截结果。"""
        req = CatchQueryRequest(
            raw_query="东海 大黄花 600-800g 活鲜",
            as_of="2026-06-15T08:00:00Z",
            max_delivery_km=750.0,
            min_order_kg=10.0,
        )
        r1 = self._run_stages(req, use_cache=True)
        self.assertEqual(r1.cache_status, "CACHE_MISS")
        self.assertIn("LOT-ND-002", [c.lot_id for c in r1.ranked])

        r2 = self._run_stages(req, use_cache=True)
        self.assertEqual(r2.cache_status, "CACHE_HIT")
        self.assertEqual([c.lot_id for c in r2.ranked], [c.lot_id for c in r1.ranked])

        self.fence.publish_order(
            {
                "order_id": "MOR-ECS-REDTIDE-2026-02",
                "version": 2,
                "title": "东海赤潮封港",
                "sea_zone": "东海",
                "species_scope": ["大黄鱼"],
                "origin_scope": ["*"],
                "gear_scope": ["*"],
                "min_weight_g": None,
                "action": "BLOCK",
                "reason_code": "RED_TIDE_CLOSURE",
                "priority": 150,
                "start_at": "2026-06-10T00:00:00Z",
                "end_at": "2026-06-25T00:00:00Z",
            }
        )
        r3 = self._run_stages(req, use_cache=True)
        self.assertEqual(r3.cache_status, "CACHE_INVALIDATED_VERSION_CHANGE")
        self.assertNotEqual(r3.policy_digest, r1.policy_digest)
        self.assertNotIn("LOT-ND-002", [c.lot_id for c in r3.ranked])

    def test_trap54_cache_invalidated_after_tank_stock_update(self) -> None:
        """TRAP-54：活水充氧池溶氧与库存变更后自动失效旧缓存并踢出缺氧货批。"""
        req = CatchQueryRequest(
            raw_query="大黄花 700g 活鲜",
            as_of="2026-06-15T08:00:00Z",
            max_delivery_km=750.0,
            min_order_kg=10.0,
        )
        r1 = self._run_stages(req, use_cache=True)
        self.assertEqual(r1.cache_status, "CACHE_MISS")
        self.assertIn("LOT-ND-012", [c.lot_id for c in r1.ranked])

        r2 = self._run_stages(req, use_cache=True)
        self.assertEqual(r2.cache_status, "CACHE_HIT")

        self.fulfill.update_tank_stock(
            {
                "tank_id": "TANK-ND-M5",
                "lot_id": "LOT-ND-012",
                "available_kg": 2.0,
                "oxygen_mg_l": 4.8,
                "tank_status": "degraded",
            }
        )
        r3 = self._run_stages(req, use_cache=True)
        self.assertEqual(r3.cache_status, "CACHE_INVALIDATED_VERSION_CHANGE")
        self.assertNotEqual(r3.stock_digest, r1.stock_digest)
        self.assertNotIn("LOT-ND-012", [c.lot_id for c in r3.ranked])

    def test_propensity_monotone_decreasing_with_position(self) -> None:
        p1 = self.fusion.propensity_at(1)
        p3 = self.fusion.propensity_at(3)
        p9 = self.fusion.propensity_at(9)
        self.assertAlmostEqual(p1, 1.0, places=6)
        self.assertGreater(p1, p3)
        self.assertGreater(p3, p9)


if __name__ == "__main__":
    unittest.main()
