"""M2 dual_retriever 单元测试：BM25F 字段加权倒排与 8 维活鲜属性向量双路召回。"""

from __future__ import annotations

from pathlib import Path
import unittest

from seafood_recall_mesh.catch_query import CatchQueryRequest, CatchQueryService
from seafood_recall_mesh.core import load_policy_config
from seafood_recall_mesh.dual_retriever import DualRetrieverService


class TestDualRetriever(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        root = Path(__file__).resolve().parents[1]
        cls.policy = load_policy_config(root / "configs" / "harbor_policy.json")
        cls.query_svc = CatchQueryService(cls.policy)
        cls.retriever = DualRetrieverService.from_catalog_file(
            root / "sample_data" / "pier_seafood_catalog.json",
            cls.query_svc,
            cls.policy,
        )

    def test_dual_recall_returns_both_lexical_and_vector_channels(self) -> None:
        q = self.query_svc.normalize(
            CatchQueryRequest(raw_query="东海 大黄花 600-800g 活鲜", as_of="2026-06-15T08:00:00Z")
        )
        bundle = self.retriever.recall(q, limit=12)
        self.assertGreaterEqual(len(bundle.lexical_hits), 3)
        self.assertGreaterEqual(len(bundle.vector_hits), 3)
        self.assertTrue(set(bundle.union_lot_ids).issuperset({"LOT-ZS-001", "LOT-ND-002", "LOT-ND-012"}))

    def test_bm25f_ranks_exact_canonical_species_above_weak_tag_overlap(self) -> None:
        q = self.query_svc.normalize(
            CatchQueryRequest(raw_query="东星斑 南海 活鲜", as_of="2026-06-15T08:00:00Z")
        )
        bundle = self.retriever.recall(q, limit=10)
        self.assertTrue(bundle.lexical_hits)
        self.assertEqual(bundle.lexical_hits[0].lot_id, "LOT-BH-006")
        self.assertEqual(bundle.lexical_hits[0].channel, "lexical_bm25f")

    def test_wild_only_filter_excludes_aquaculture_lots(self) -> None:
        q = self.query_svc.normalize(
            CatchQueryRequest(
                raw_query="东海 大黄花 700g 只要海捕",
                as_of="2026-06-15T08:00:00Z",
                wild_only=True,
            )
        )
        bundle = self.retriever.recall(q, limit=15)
        lots_map = self.retriever.get_lots_map()
        for lot_id in bundle.union_lot_ids:
            self.assertEqual(lots_map[lot_id].origin_type, "wild")
        self.assertIn("LOT-ZS-001", bundle.union_lot_ids)
        self.assertNotIn("LOT-ND-002", bundle.union_lot_ids)

    def test_nonexistent_species_returns_empty_bundle(self) -> None:
        q = self.query_svc.normalize(
            CatchQueryRequest(raw_query="北极冰川帝王鲑 9999g", as_of="2026-06-15T08:00:00Z")
        )
        bundle = self.retriever.recall(q, limit=10)
        self.assertEqual(len(bundle.lexical_hits), 0)
        self.assertEqual(len(bundle.vector_hits), 0)
        self.assertEqual(len(bundle.union_lot_ids), 0)

    def test_raw_scores_span_heterogeneous_scales(self) -> None:
        q = self.query_svc.normalize(
            CatchQueryRequest(raw_query="东海 大黄鱼 活鲜", as_of="2026-06-15T08:00:00Z")
        )
        bundle = self.retriever.recall(q, limit=10)
        max_lex = max(c.raw_score for c in bundle.lexical_hits)
        max_vec = max(c.raw_score for c in bundle.vector_hits)
        self.assertGreater(max_lex, 2.0)
        self.assertLessEqual(max_vec, 1.0001)

    def test_catalog_lookup_returns_expected_lot_metadata(self) -> None:
        lot = self.retriever.get_lot("LOT-ND-012")
        self.assertIsNotNone(lot)
        assert lot is not None
        self.assertEqual(lot.species_canonical, "大黄鱼")
        self.assertEqual(lot.sea_zone, "闽东近海")
        self.assertIsNone(self.retriever.get_lot("LOT-UNKNOWN-999"))


if __name__ == "__main__":
    unittest.main()
