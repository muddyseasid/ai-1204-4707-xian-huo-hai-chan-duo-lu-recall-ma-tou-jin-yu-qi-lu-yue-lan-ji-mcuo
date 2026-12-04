"""M1 对外服务门面：提供买家海产查询解析与批量校验能力。"""

from __future__ import annotations

from typing import Any

from seafood_recall_mesh.catch_query.contracts import CatchQueryRequest, NormalizedCatchQuery
from seafood_recall_mesh.catch_query.parser import CatchQueryParser, tokenize_seafood_text


class CatchQueryService:
    """买家鲜活海产查询解析服务。"""

    def __init__(self, policy_config: dict[str, Any]) -> None:
        self._policy_config = policy_config
        self._parser = CatchQueryParser(policy_config)

    def normalize(self, request: CatchQueryRequest) -> NormalizedCatchQuery:
        """解析原始查询请求并输出标准化检索与履约上下文。"""
        return self._parser.parse(request)

    def normalize_from_dict(self, payload: dict[str, Any]) -> NormalizedCatchQuery:
        """从 JSON 字典构建并解析买家检索请求。"""
        req = CatchQueryRequest(
            raw_query=str(payload.get("raw_query", payload.get("query", ""))),
            as_of=payload.get("as_of"),
            buyer_lat=payload.get("buyer_lat"),
            buyer_lon=payload.get("buyer_lon"),
            buyer_city=str(payload.get("buyer_city", "")),
            max_delivery_km=payload.get("max_delivery_km"),
            min_order_kg=float(payload.get("min_order_kg", 5.0)),
            wild_only=bool(payload.get("wild_only", False)),
            top_k=int(payload.get("top_k", 10)),
            query_id=str(payload.get("query_id", "")),
            relevant_lot_ids=tuple(payload.get("relevant_lot_ids", ())),
        )
        return self._parser.parse(req)

    def tokenize(self, text: str) -> tuple[str, ...]:
        """复用海产分词器，供索引与检索门面保持一致的分词结果。"""
        return tokenize_seafood_text(text)

    def supported_aliases(self) -> dict[str, str]:
        """返回当前配置的品种俗名到标准学名映射表。"""
        return dict(self._parser.species_aliases)
