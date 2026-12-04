"""多字段加权 BM25F 词法倒排引擎与 8 维冷链活鲜属性余弦向量索引。"""

from __future__ import annotations

from collections import Counter, defaultdict
import math
from typing import Any, Callable

from seafood_recall_mesh.catch_query.contracts import NormalizedCatchQuery
from seafood_recall_mesh.dual_retriever.contracts import (
    DualRecallBundle,
    RecallCandidate,
    SeafoodLot,
)

FIELDS = ("species_canonical", "aliases_text", "sea_zone", "grade_tags", "harbor_name")


def _l2_normalize(vec: tuple[float, ...]) -> tuple[float, ...]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return tuple(0.0 for _ in vec)
    return tuple(v / norm for v in vec)


def _cosine_similarity(vec_a: tuple[float, ...], vec_b: tuple[float, ...]) -> float:
    if len(vec_a) != len(vec_b) or not vec_a:
        return 0.0
    return sum(a * b for a, b in zip(vec_a, vec_b))


class DualIndexEngine:
    """同时维护 BM25F 多字段倒排索引与归一化属性向量表的双路检索引擎。"""

    def __init__(
        self,
        lots: list[SeafoodLot],
        tokenizer: Callable[[str], tuple[str, ...]],
        bm25f_cfg: dict[str, Any] | None = None,
    ) -> None:
        cfg = bm25f_cfg or {}
        self.k1: float = float(cfg.get("k1", 1.35))
        self.field_weights: dict[str, float] = {
            "species_canonical": 3.0,
            "aliases_text": 1.9,
            "sea_zone": 2.3,
            "grade_tags": 1.4,
            "harbor_name": 1.2,
            **{k: float(v) for k, v in cfg.get("field_weights", {}).items()},
        }
        self.field_b: dict[str, float] = {
            "species_canonical": 0.45,
            "aliases_text": 0.65,
            "sea_zone": 0.35,
            "grade_tags": 0.55,
            "harbor_name": 0.50,
            **{k: float(v) for k, v in cfg.get("field_b", {}).items()},
        }
        self._tokenizer = tokenizer
        self.lots_by_id: dict[str, SeafoodLot] = {}
        self._postings: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(dict))
        self._doc_field_lens: dict[str, dict[str, int]] = {}
        self._avg_field_lens: dict[str, float] = {f: 1.0 for f in FIELDS}
        self._df: dict[str, int] = {}
        self._unit_vectors: dict[str, tuple[float, ...]] = {}
        self._build_index(lots)

    def _lot_field_texts(self, lot: SeafoodLot) -> dict[str, str]:
        return {
            "species_canonical": lot.species_canonical,
            "aliases_text": " ".join(lot.aliases),
            "sea_zone": lot.sea_zone,
            "grade_tags": " ".join(lot.grade_tags),
            "harbor_name": lot.harbor_name,
        }

    def _build_index(self, lots: list[SeafoodLot]) -> None:
        field_totals: dict[str, int] = {f: 0 for f in FIELDS}
        term_docs: dict[str, set[str]] = defaultdict(set)

        for lot in lots:
            self.lots_by_id[lot.lot_id] = lot
            self._unit_vectors[lot.lot_id] = _l2_normalize(lot.attr_vector)
            texts = self._lot_field_texts(lot)
            self._doc_field_lens[lot.lot_id] = {}
            for field_name in FIELDS:
                toks = self._tokenizer(texts[field_name])
                self._doc_field_lens[lot.lot_id][field_name] = len(toks)
                field_totals[field_name] += len(toks)
                counts = Counter(toks)
                for term, tf in counts.items():
                    self._postings[term][lot.lot_id][field_name] = tf
                    term_docs[term].add(lot.lot_id)

        doc_count = max(1, len(self.lots_by_id))
        for field_name in FIELDS:
            self._avg_field_lens[field_name] = max(1.0, field_totals[field_name] / doc_count)
        self._df = {term: len(docs) for term, docs in term_docs.items()}

    def _idf(self, term: str) -> float:
        n_docs = max(1, len(self.lots_by_id))
        df = self._df.get(term, 0)
        return math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))

    def search_lexical_bm25f(
        self, query: NormalizedCatchQuery, limit: int = 20
    ) -> tuple[RecallCandidate, ...]:
        """执行多字段加权 BM25F 词法检索。"""
        if not query.tokens or not self.lots_by_id:
            return ()

        lot_scores: dict[str, float] = defaultdict(float)
        lot_terms: dict[str, list[str]] = defaultdict(list)

        for term in query.tokens:
            postings = self._postings.get(term)
            if not postings:
                continue
            idf = self._idf(term)
            for lot_id, field_tfs in postings.items():
                lot = self.lots_by_id[lot_id]
                if query.wild_only and lot.origin_type != "wild":
                    continue
                if query.canonical_species and lot.species_canonical not in query.canonical_species:
                    continue
                weighted_tf = 0.0
                for field_name, tf in field_tfs.items():
                    w_f = self.field_weights.get(field_name, 1.0)
                    b_f = self.field_b.get(field_name, 0.5)
                    dl = self._doc_field_lens[lot_id].get(field_name, 1)
                    avgdl = self._avg_field_lens.get(field_name, 1.0)
                    denom = (1.0 - b_f) + b_f * (dl / avgdl)
                    weighted_tf += w_f * (tf / max(1e-9, denom))
                score_delta = idf * ((weighted_tf * (self.k1 + 1.0)) / (self.k1 + weighted_tf))
                lot_scores[lot_id] += score_delta
                lot_terms[lot_id].append(term)

        # 对精准命中的品种与海域施加结构化加权放大（突出异构尺度特性）
        for lot_id in list(lot_scores):
            lot = self.lots_by_id[lot_id]
            if query.canonical_species and lot.species_canonical in query.canonical_species:
                lot_scores[lot_id] *= 1.45
            if query.sea_zones and lot.sea_zone in query.sea_zones:
                lot_scores[lot_id] *= 1.20

        ranked = sorted(lot_scores.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
        return tuple(
            RecallCandidate(
                lot_id=lot_id,
                channel="lexical_bm25f",
                raw_score=score,
                rank=idx + 1,
                matched_terms=tuple(sorted(set(lot_terms[lot_id]))),
            )
            for idx, (lot_id, score) in enumerate(ranked)
            if score > 0.0
        )

    def search_attribute_vector(
        self,
        query: NormalizedCatchQuery,
        lexical_lot_ids: set[str],
        limit: int = 20,
        min_cosine: float = 0.62,
    ) -> tuple[RecallCandidate, ...]:
        """基于 8 维活鲜冷链属性余弦相似度进行语义/属性补充召回。"""
        if not self.lots_by_id or not query.raw_query.strip():
            return ()
        # 若词法完全无命中且查询未识别出任何已知品种/海域/等级，避免无关品种误召回
        if (
            not lexical_lot_ids
            and not query.canonical_species
            and not query.sea_zones
            and not query.grade_preferences
        ):
            return ()

        q_vec = _l2_normalize(query.attribute_intent_vector)
        scored: list[tuple[str, float, tuple[str, ...]]] = []
        for lot_id, lot in self.lots_by_id.items():
            if query.wild_only and lot.origin_type != "wild":
                continue
            if query.canonical_species and lot.species_canonical not in query.canonical_species:
                continue
            cos = _cosine_similarity(q_vec, self._unit_vectors[lot_id])
            weight_factor = 1.0
            if query.weight_spec.target_g is not None:
                gap = abs(lot.unit_weight_g - query.weight_spec.target_g)
                scale = max(250.0, query.weight_spec.target_g * 0.6)
                weight_factor = math.exp(-((gap / scale) ** 2))
            adjusted = cos * (0.65 + 0.35 * weight_factor)
            if adjusted < min_cosine:
                continue
            tags = []
            if query.weight_spec.matches_weight(lot.unit_weight_g):
                tags.append("weight_spec_match")
            if lot.sea_zone in query.sea_zones:
                tags.append(f"zone:{lot.sea_zone}")
            if lot.species_canonical in query.canonical_species:
                tags.append(f"species:{lot.species_canonical}")
            scored.append((lot_id, adjusted, tuple(tags)))

        scored.sort(key=lambda item: (-item[1], item[0]))
        return tuple(
            RecallCandidate(
                lot_id=lot_id,
                channel="attribute_vector",
                raw_score=score,
                rank=idx + 1,
                matched_terms=tags,
            )
            for idx, (lot_id, score, tags) in enumerate(scored[:limit])
        )

    def retrieve(self, query: NormalizedCatchQuery, limit: int = 20) -> DualRecallBundle:
        lexical = self.search_lexical_bm25f(query, limit=limit)
        lexical_ids = {c.lot_id for c in lexical}
        vector = self.search_attribute_vector(query, lexical_lot_ids=lexical_ids, limit=limit)
        union_ids: list[str] = []
        seen: set[str] = set()
        for cand in (*lexical, *vector):
            if cand.lot_id not in seen:
                seen.add(cand.lot_id)
                union_ids.append(cand.lot_id)
        return DualRecallBundle(
            query_id=query.query_id,
            lexical_hits=lexical,
            vector_hits=vector,
            union_lot_ids=tuple(union_ids),
            catalog_size=len(self.lots_by_id),
        )
