"""纯标准库 ThreadingHTTPServer 诊断与业务 API 服务（内置进程内 dispatch_request 分发器）。"""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from seafood_recall_mesh.harbor_evidence.service import HarborEvidenceService

ROUTE_SPEC = (
    {"method": "GET", "path": "/healthz", "summary": "服务健康检查与当前版本摘要"},
    {"method": "GET", "path": "/routes", "summary": "列出全部已注册 HTTP 路由"},
    {"method": "GET", "path": "/api/state/version", "summary": "查询策略与库存版本摘要"},
    {"method": "GET", "path": "/api/moratorium/overlaps", "summary": "检测活跃禁渔通告生效窗重叠冲突"},
    {"method": "GET", "path": "/api/audits", "summary": "列出最近履约审计单摘要"},
    {"method": "GET", "path": "/api/audit/{receipt_id}", "summary": "按单号查询并核验履约审计单"},
    {"method": "POST", "path": "/api/recall", "summary": "执行鲜活海产多路召回与禁渔活鲜履约过滤"},
    {"method": "POST", "path": "/api/moratorium/orders", "summary": "发布或升级禁渔通告并失效陈旧缓存"},
    {"method": "POST", "path": "/api/tanks/stock", "summary": "更新码头活水充氧池库存与溶氧状态"},
    {"method": "POST", "path": "/api/tanks/readings/backfill", "summary": "补报历史探头读数并定点失效受影响召回缓存"},
)


def _decode_json_body(body_bytes: bytes) -> dict[str, Any]:
    if not body_bytes:
        return {}
    parsed = json.loads(body_bytes.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("JSON request body must be an object")
    return parsed


def dispatch_request(
    service: HarborEvidenceService,
    method: str,
    raw_path: str,
    body_bytes: bytes = b"",
) -> tuple[int, dict[str, Any]]:
    """无网络依赖的纯函数式请求分发器，供 HTTP Handler 与单元测试共用。"""
    verb = method.upper()
    parsed_url = urlparse(raw_path)
    path = parsed_url.path.rstrip("/") or "/"
    query_params = parse_qs(parsed_url.query)

    try:
        if verb == "GET" and path == "/healthz":
            return HTTPStatus.OK.value, {
                "status": "ok",
                "service": "seafood_recall_mesh",
                "digests": service.store.get_state_digests(),
            }

        if verb == "GET" and path == "/routes":
            return HTTPStatus.OK.value, {"routes": list(ROUTE_SPEC)}

        if verb == "GET" and path == "/api/state/version":
            return HTTPStatus.OK.value, service.store.get_state_digests()

        if verb == "GET" and path == "/api/moratorium/overlaps":
            conflicts = service.fence_service.inspect_overlaps()
            return HTTPStatus.OK.value, {
                "overlap_count": len(conflicts),
                "overlap_conflicts": [c.to_dict() for c in conflicts],
            }

        if verb == "GET" and path == "/api/audits":
            limit_raw = query_params.get("limit", ["20"])[0]
            limit = max(1, min(100, int(limit_raw)))
            receipts = service.list_receipts(limit=limit)
            return HTTPStatus.OK.value, {
                "count": len(receipts),
                "receipts": [
                    {
                        "receipt_id": r["receipt_id"],
                        "query_id": r["query_id"],
                        "status_code": r["status_code"],
                        "cache_status": r["cache_status"],
                        "verified": service.verify_receipt(r),
                    }
                    for r in receipts
                ],
            }

        if verb == "GET" and path.startswith("/api/audit/"):
            receipt_id = path[len("/api/audit/") :]
            receipt = service.get_receipt(receipt_id)
            if receipt is None:
                return HTTPStatus.NOT_FOUND.value, {
                    "error": "RECEIPT_NOT_FOUND",
                    "receipt_id": receipt_id,
                }
            return HTTPStatus.OK.value, {
                "verified": service.verify_receipt(receipt),
                "receipt": receipt,
            }

        if verb == "POST" and path == "/api/recall":
            payload = _decode_json_body(body_bytes)
            use_cache = bool(payload.get("use_cache", True))
            envelope = service.execute_query(payload, use_cache=use_cache)
            return HTTPStatus.OK.value, envelope.to_dict()

        if verb == "POST" and path == "/api/moratorium/orders":
            payload = _decode_json_body(body_bytes)
            if not payload.get("order_id") or not payload.get("sea_zone"):
                return HTTPStatus.BAD_REQUEST.value, {
                    "error": "INVALID_MORATORIUM_ORDER",
                    "message": "order_id and sea_zone are required",
                }
            res = service.fence_service.publish_order(payload)
            return HTTPStatus.OK.value, res

        if verb == "POST" and path == "/api/tanks/stock":
            payload = _decode_json_body(body_bytes)
            if not payload.get("tank_id") or not payload.get("lot_id"):
                return HTTPStatus.BAD_REQUEST.value, {
                    "error": "INVALID_TANK_STOCK",
                    "message": "tank_id and lot_id are required",
                }
            res = service.fulfill_service.update_tank_stock(payload)
            return HTTPStatus.OK.value, res

        if verb == "POST" and path == "/api/tanks/readings/backfill":
            payload = _decode_json_body(body_bytes)
            if (
                not payload.get("tank_id")
                or not payload.get("lot_id")
                or not payload.get("reading_ts")
            ):
                return HTTPStatus.BAD_REQUEST.value, {
                    "error": "INVALID_TANK_READING",
                    "message": "tank_id, lot_id and reading_ts are required",
                }
            res = service.fulfill_service.backfill_tank_reading(payload)
            return HTTPStatus.OK.value, res

        return HTTPStatus.NOT_FOUND.value, {
            "error": "ROUTE_NOT_FOUND",
            "method": verb,
            "path": path,
        }
    except (ValueError, KeyError, json.JSONDecodeError) as exc:
        return HTTPStatus.BAD_REQUEST.value, {
            "error": "BAD_REQUEST",
            "message": str(exc),
        }


def make_handler(service: HarborEvidenceService) -> type[BaseHTTPRequestHandler]:
    class HarborMeshHandler(BaseHTTPRequestHandler):
        def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
            encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            code, payload = dispatch_request(service, "GET", self.path)
            self._send_json(code, payload)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length) if length > 0 else b""
            code, payload = dispatch_request(service, "POST", self.path, raw_body)
            self._send_json(code, payload)

        def log_message(self, format: str, *args: Any) -> None:
            return

    return HarborMeshHandler


def create_server(
    host: str,
    port: int,
    service: HarborEvidenceService,
) -> ThreadingHTTPServer:
    handler_cls = make_handler(service)
    return ThreadingHTTPServer((host, port), handler_cls)


def main() -> None:
    parser = argparse.ArgumentParser(description="鲜活海产多路召回与禁渔履约 HTTP 服务")
    parser.add_argument("--host", default=os.environ.get("HARBOR_SERVER_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("HARBOR_SERVER_PORT", "8000")))
    parser.add_argument("--db", default=os.environ.get("HARBOR_DB_PATH", "data/harbor_mesh.sqlite3"))
    parser.add_argument("--sample-dir", default=os.environ.get("HARBOR_SAMPLE_DIR"))
    parser.add_argument("--policy", default=os.environ.get("HARBOR_POLICY_PATH"))
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[2]
    sample_dir = Path(args.sample_dir) if args.sample_dir else (root / "sample_data")
    policy_path = Path(args.policy) if args.policy else (root / "configs" / "harbor_policy.json")

    service = HarborEvidenceService.build_default(
        db_path=args.db,
        sample_dir=sample_dir,
        policy_path=policy_path,
    )
    server = create_server(args.host, args.port, service)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        service.store.close()


if __name__ == "__main__":
    main()
