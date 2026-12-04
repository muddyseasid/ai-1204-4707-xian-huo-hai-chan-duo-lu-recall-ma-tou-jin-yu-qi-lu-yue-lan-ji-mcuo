"""M1 catch_query 单元测试：俗名归一、海域识别、规格解析、时点锁定与意图向量。"""

from __future__ import annotations

import math
from pathlib import Path
import unittest

from seafood_recall_mesh.catch_query import CatchQueryRequest, CatchQueryService
from seafood_recall_mesh.core import load_policy_config


class TestCatchQuery(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        root = Path(__file__).resolve().parents[1]
        cls.policy = load_policy_config(root / "configs" / "harbor_policy.json")
        cls.service = CatchQueryService(cls.policy)

    def test_dialect_species_alias_normalization(self) -> None:
        req = CatchQueryRequest(
            raw_query="东海 大黄花 红膏蟹 花龙 活鲜",
            as_of="2026-06-15T08:00:00Z",
        )
        norm = self.service.normalize(req)
        self.assertIn("大黄鱼", norm.canonical_species)
        self.assertIn("三疣梭子蟹", norm.canonical_species)
        self.assertIn("锦绣龙虾", norm.canonical_species)
        rewrite_map = dict(norm.alias_rewrites)
        self.assertEqual(rewrite_map["大黄花"], "大黄鱼")
        self.assertEqual(rewrite_map["红膏蟹"], "三疣梭子蟹")
        self.assertEqual(rewrite_map["花龙"], "锦绣龙虾")

    def test_sea_zone_alias_and_radius_extraction(self) -> None:
        req = CatchQueryRequest(
            raw_query="舟山 岱衢族黄鱼 500km 活鲜",
            as_of="2026-06-15T08:00:00Z",
        )
        norm = self.service.normalize(req)
        self.assertIn("东海", norm.sea_zones)
        self.assertIn("大黄鱼", norm.canonical_species)
        self.assertAlmostEqual(norm.max_delivery_km, 500.0)

    def test_weight_range_and_unit_conversions(self) -> None:
        range_norm = self.service.normalize(
            CatchQueryRequest(raw_query="大黄鱼 500-900g 活鲜", as_of="2026-06-15T08:00:00Z")
        )
        self.assertEqual(range_norm.weight_spec.min_g, 500)
        self.assertEqual(range_norm.weight_spec.max_g, 900)
        self.assertEqual(range_norm.weight_spec.target_g, 700)
        self.assertTrue(range_norm.weight_spec.matches_weight(720))
        self.assertFalse(range_norm.weight_spec.matches_weight(210))

        jin_norm = self.service.normalize(
            CatchQueryRequest(raw_query="东星斑 1.5斤", as_of="2026-06-15T08:00:00Z")
        )
        self.assertEqual(jin_norm.weight_spec.target_g, 750)
        self.assertIn("豹纹鳃棘鲈", jin_norm.canonical_species)

    def test_missing_or_dirty_timestamp_falls_back_with_warning(self) -> None:
        missing = self.service.normalize(CatchQueryRequest(raw_query="东海 梭子蟹", as_of=""))
        self.assertTrue(missing.ts_fallback_applied)
        self.assertIn("MISSING_AS_OF_FALLBACK_DEFAULT", missing.warnings)
        self.assertEqual(missing.as_of_ts, "2026-06-15T08:00:00Z")

        invalid = self.service.normalize(CatchQueryRequest(raw_query="东海 梭子蟹", as_of="not-a-date"))
        self.assertTrue(invalid.ts_fallback_applied)
        self.assertIn("INVALID_AS_OF_FALLBACK_DEFAULT", invalid.warnings)

    def test_wild_only_phrase_detection_and_intent_vector_unit_norm(self) -> None:
        norm = self.service.normalize(
            CatchQueryRequest(
                raw_query="舟山 只要海捕 大黄花 特级 700g",
                as_of="2026-06-15T08:00:00Z",
            )
        )
        self.assertTrue(norm.wild_only)
        self.assertEqual(len(norm.attribute_intent_vector), 8)
        vec_norm = math.sqrt(sum(v * v for v in norm.attribute_intent_vector))
        self.assertAlmostEqual(vec_norm, 1.0, places=4)

    def test_query_fingerprint_deterministic_across_equivalent_dict_inputs(self) -> None:
        q1 = self.service.normalize_from_dict(
            {"raw_query": "东海 大黄花 600g", "as_of": "2026-06-15T08:00:00Z", "min_order_kg": 10.0}
        )
        q2 = self.service.normalize_from_dict(
            {"query": "东海 大黄花 600g", "as_of": "2026-06-15T08:00:00+00:00", "min_order_kg": 10}
        )
        self.assertEqual(q1.query_fingerprint, q2.query_fingerprint)
        self.assertEqual(q1.as_of_epoch, q2.as_of_epoch)
        self.assertGreater(len(self.service.supported_aliases()), 10)


if __name__ == "__main__":
    unittest.main()
