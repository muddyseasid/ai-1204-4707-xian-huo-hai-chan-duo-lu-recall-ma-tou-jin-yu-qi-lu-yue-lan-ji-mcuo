"""M7 harbor_evidence 单元测试：多跳候选漏斗折损归因、禁渔原因码清单与 SHA-256 可复核审计单。"""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from seafood_recall_mesh.harbor_evidence import HarborEvidenceService


class TestHarborEvidence(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1]
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "evidence_test.sqlite3"
        self.service = HarborEvidenceService.build_default(
            db_path=self.db_path,
            sample_dir=self.root / "sample_data",
            policy_path=self.root / "configs" / "harbor_policy.json",
        )

    def tearDown(self) -> None:
        self.service.store.close()
        self.tmp.cleanup()

    def test_funnel_hops_conservation_and_valid_drop_ratios(self) -> None:
        env = self.service.execute_query(
            {
                "raw_query": "东海 大黄花 500-900g 活鲜",
                "as_of": "2026-06-15T08:00:00Z",
                "max_delivery_km": 750.0,
                "min_order_kg": 10.0,
            },
            use_cache=False,
        )
        hops = env.audit_receipt.funnel_hops
        self.assertEqual(len(hops), 5)
        for hop in hops:
            self.assertEqual(hop.input_count - hop.output_count, hop.dropped_count)
            self.assertGreaterEqual(hop.drop_ratio, 0.0)
            self.assertLessEqual(hop.drop_ratio, 1.0)
        # 校验上一跳输出等于下一跳输入
        for prev_hop, next_hop in zip(hops, hops[1:]):
            self.assertEqual(prev_hop.output_count, next_hop.input_count)

    def test_receipt_checksum_verification_detects_tampering(self) -> None:
        env = self.service.execute_query(
            {
                "raw_query": "东海 大黄花 活鲜",
                "as_of": "2026-06-15T08:00:00Z",
                "max_delivery_km": 750.0,
            },
            use_cache=False,
        )
        self.assertTrue(self.service.verify_receipt(env.audit_receipt))
        tampered = env.audit_receipt.to_dict()
        tampered["released_lot_ids"] = ["LOT-FAKE-999"]
        self.assertFalse(self.service.verify_receipt(tampered))

    def test_reason_code_counts_match_drop_attributions(self) -> None:
        env = self.service.execute_query(
            {
                "raw_query": "东海 大黄花 活鲜",
                "as_of": "2026-06-15T08:00:00Z",
                "max_delivery_km": 750.0,
            },
            use_cache=False,
        )
        receipt = env.audit_receipt
        recounted: dict[str, int] = {}
        for attr in receipt.drop_attributions:
            for code in attr.reason_codes:
                recounted[code] = recounted.get(code, 0) + 1
        self.assertEqual(receipt.reason_code_counts, recounted)
        self.assertIn("MORATORIUM_ZONE_BAN", receipt.reason_code_counts)
        self.assertIn("SIZE_UNDER_LIMIT", receipt.reason_code_counts)

    def test_receipt_persisted_and_queryable_from_sqlite(self) -> None:
        env = self.service.execute_query(
            {
                "raw_query": "东星斑 南海 活鲜",
                "as_of": "2026-06-15T08:00:00Z",
                "max_delivery_km": 2000.0,
            },
            use_cache=False,
        )
        rid = env.audit_receipt.receipt_id
        loaded = self.service.get_receipt(rid)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded["receipt_id"], rid)
        self.assertTrue(self.service.verify_receipt(loaded))
        recent = self.service.list_receipts(limit=5)
        self.assertTrue(any(r["receipt_id"] == rid for r in recent))

    def test_cached_execution_records_cache_hop_receipt(self) -> None:
        req = {
            "raw_query": "东海 大黄花 活鲜",
            "as_of": "2026-06-15T08:00:00Z",
            "max_delivery_km": 750.0,
        }
        first = self.service.execute_query(req, use_cache=True)
        second = self.service.execute_query(req, use_cache=True)
        self.assertEqual(first.audit_receipt.cache_status, "CACHE_MISS")
        self.assertEqual(second.audit_receipt.cache_status, "CACHE_HIT")
        self.assertEqual(second.audit_receipt.funnel_hops[0].stage, "debiased_fusion_cache")
        self.assertTrue(self.service.verify_receipt(second.audit_receipt))

    def test_overlap_conflict_count_reflected_in_audit_receipt(self) -> None:
        self.service.fence_service.publish_order(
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
        env = self.service.execute_query(
            {
                "raw_query": "东海 大黄花 活鲜",
                "as_of": "2026-06-15T08:00:00Z",
                "max_delivery_km": 750.0,
            },
            use_cache=False,
        )
        self.assertGreaterEqual(env.audit_receipt.overlap_conflict_count, 1)
        self.assertTrue(
            any(w.startswith("MORATORIUM_WINDOW_OVERLAPS:") for w in env.audit_receipt.warnings)
        )


if __name__ == "__main__":
    unittest.main()
