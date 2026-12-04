"""M3 score_calibrator 单元测试：TRAP-50 尺度不变 RRF/分位数融合与 TRAP-31 数值稳定 Softmax/LogSumExp。"""

from __future__ import annotations

import math
import unittest

from seafood_recall_mesh.dual_retriever.contracts import DualRecallBundle, RecallCandidate
from seafood_recall_mesh.score_calibrator import ScoreCalibratorService


class TestScoreCalibrator(unittest.TestCase):
    def setUp(self) -> None:
        self.service = ScoreCalibratorService(
            {
                "calibration": {
                    "rrf_k": 45.0,
                    "lexical_weight": 0.55,
                    "vector_weight": 0.45,
                    "quantile_blend": 0.35,
                    "softmax_temperature": 0.65,
                }
            }
        )

    def _make_bundle(self, lex_scale: float = 1.0, vec_scale: float = 1.0) -> DualRecallBundle:
        lex = (
            RecallCandidate("LOT-A", "lexical_bm25f", 18.4 * lex_scale, 1),
            RecallCandidate("LOT-B", "lexical_bm25f", 12.1 * lex_scale, 2),
            RecallCandidate("LOT-C", "lexical_bm25f", 7.3 * lex_scale, 3),
        )
        vec = (
            RecallCandidate("LOT-B", "attribute_vector", 0.96 * vec_scale, 1),
            RecallCandidate("LOT-C", "attribute_vector", 0.91 * vec_scale, 2),
            RecallCandidate("LOT-A", "attribute_vector", 0.64 * vec_scale, 3),
            RecallCandidate("LOT-D", "attribute_vector", 0.60 * vec_scale, 4),
        )
        return DualRecallBundle(
            query_id="Q-SCALE-TEST",
            lexical_hits=lex,
            vector_hits=vec,
            union_lot_ids=("LOT-A", "LOT-B", "LOT-C", "LOT-D"),
            catalog_size=14,
        )

    def test_trap50_scale_invariance_bm25_and_cosine(self) -> None:
        """TRAP-50：放大词法分 1000 倍或缩小向量分 0.001 倍，校准融合分数与排序严格不变。"""
        base = self.service.calibrate_bundle(self._make_bundle(1.0, 1.0))
        scaled_lex = self.service.calibrate_bundle(self._make_bundle(1000.0, 1.0))
        scaled_vec = self.service.calibrate_bundle(self._make_bundle(1.0, 0.001))
        scaled_both = self.service.calibrate_bundle(self._make_bundle(500.0, 0.02))

        base_order = [c.lot_id for c in base.candidates]
        self.assertEqual([c.lot_id for c in scaled_lex.candidates], base_order)
        self.assertEqual([c.lot_id for c in scaled_vec.candidates], base_order)
        self.assertEqual([c.lot_id for c in scaled_both.candidates], base_order)
        for c0, c1 in zip(base.candidates, scaled_both.candidates):
            self.assertAlmostEqual(c0.fused_score, c1.fused_score, places=9)
            self.assertAlmostEqual(c0.softmax_prob, c1.softmax_prob, places=9)

        # 反例对照：若采用朴素线性加权 (0.55*bm25 + 0.45*cos)，缩放向量路会直接翻转冠军
        naive_base = {"LOT-A": 0.55 * 18.4 + 0.45 * 0.64, "LOT-B": 0.55 * 12.1 + 0.45 * 0.96}
        naive_scaled = {"LOT-A": 0.55 * 18.4 + 0.45 * 64.0, "LOT-B": 0.55 * 12.1 + 0.45 * 96.0}
        self.assertEqual(max(naive_base, key=naive_base.get), "LOT-A")
        self.assertEqual(max(naive_scaled, key=naive_scaled.get), "LOT-B")

    def test_trap31_extreme_scores_softmax_and_logsumexp(self) -> None:
        """TRAP-31：在 +/-1e300 与 +/-1e6 极端分数输入下 Softmax 与 LogSumExp 无 NaN/Inf 且概率和为 1。"""
        extreme_cases = [
            [1e300, 1e300 - 1.0, -1e300],
            [-1e300, -1e300, -1e300],
            [1e6, 0.0, -1e6],
            [1e308, -1e308],
        ]
        for scores in extreme_cases:
            probs = self.service.softmax(scores, temperature=0.5)
            lse = self.service.logsumexp(scores, temperature=0.5)
            self.assertEqual(len(probs), len(scores))
            self.assertTrue(all(math.isfinite(p) and 0.0 <= p <= 1.0 for p in probs))
            self.assertAlmostEqual(sum(probs), 1.0, places=9)
            self.assertTrue(math.isfinite(lse))

    def test_trap31_nonfinite_nan_inf_sanitization(self) -> None:
        """TRAP-31：输入包含 NaN / +Inf / -Inf 时自动清洗并产出有限合法概率分布。"""
        dirty = DualRecallBundle(
            query_id="Q-DIRTY-SCORE",
            lexical_hits=(
                RecallCandidate("LOT-1", "lexical_bm25f", float("inf"), 1),
                RecallCandidate("LOT-2", "lexical_bm25f", 9.5, 2),
                RecallCandidate("LOT-3", "lexical_bm25f", float("nan"), 3),
            ),
            vector_hits=(
                RecallCandidate("LOT-2", "attribute_vector", 0.9, 1),
                RecallCandidate("LOT-3", "attribute_vector", float("-inf"), 2),
            ),
            union_lot_ids=("LOT-1", "LOT-2", "LOT-3"),
            catalog_size=3,
        )
        res = self.service.calibrate_bundle(dirty)
        self.assertEqual(res.sanitized_nonfinite_count, 3)
        self.assertAlmostEqual(res.softmax_sum, 1.0, places=9)
        for cand in res.candidates:
            self.assertTrue(math.isfinite(cand.fused_score))
            self.assertTrue(math.isfinite(cand.softmax_prob))

    def test_rrf_dual_channel_hit_outperforms_single_channel_tail(self) -> None:
        res = self.service.calibrate_bundle(self._make_bundle())
        by_id = {c.lot_id: c for c in res.candidates}
        self.assertGreater(by_id["LOT-B"].fused_score, by_id["LOT-D"].fused_score)
        self.assertEqual(len(by_id["LOT-B"].channels), 2)
        self.assertEqual(len(by_id["LOT-D"].channels), 1)

    def test_empty_recall_bundle_returns_safe_empty_status(self) -> None:
        empty = DualRecallBundle("Q-EMPTY", (), (), (), 14)
        res = self.service.calibrate_bundle(empty)
        self.assertEqual(res.status, "EMPTY_CANDIDATES")
        self.assertEqual(len(res.candidates), 0)
        self.assertEqual(res.softmax_sum, 0.0)

    def test_tie_breaking_deterministic_by_lot_id(self) -> None:
        tied = DualRecallBundle(
            query_id="Q-TIE",
            lexical_hits=(
                RecallCandidate("LOT-Z", "lexical_bm25f", 10.0, 1),
                RecallCandidate("LOT-A", "lexical_bm25f", 10.0, 2),
            ),
            vector_hits=(),
            union_lot_ids=("LOT-Z", "LOT-A"),
            catalog_size=2,
        )
        res = self.service.calibrate_bundle(tied)
        self.assertEqual([c.lot_id for c in res.candidates], ["LOT-A", "LOT-Z"])


if __name__ == "__main__":
    unittest.main()
