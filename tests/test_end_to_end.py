"""端到端集成测试：CLI 子命令、HTTP dispatch_request 路由、跨模块版本传播与脏数据降级。"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from seafood_recall_mesh.cli import main as cli_main
from seafood_recall_mesh.harbor_evidence import HarborEvidenceService
from seafood_recall_mesh.server import dispatch_request


class TestEndToEndMesh(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1]
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "e2e_harbor.sqlite3"
        self.service = HarborEvidenceService.build_default(
            db_path=self.db_path,
            sample_dir=self.root / "sample_data",
            policy_path=self.root / "configs" / "harbor_policy.json",
        )

    def tearDown(self) -> None:
        self.service.store.close()
        self.tmp.cleanup()

    def _run_cli(self, argv: list[str]) -> dict:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli_main(argv)
        self.assertEqual(code, 0)
        return json.loads(buf.getvalue())

    def test_cli_demo_and_degraded_subcommands(self) -> None:
        demo_out = self._run_cli(["demo"])
        self.assertEqual(demo_out["mode"], "demo")
        self.assertEqual(demo_out["step_1_initial_recall"]["status_code"], "OK")
        self.assertEqual(demo_out["step_1_initial_recall"]["cache_status"], "CACHE_MISS")
        self.assertEqual(demo_out["step_2_cached_repeat"]["cache_status"], "CACHE_HIT")
        self.assertEqual(
            demo_out["step_4_post_update_recall"]["cache_status"],
            "CACHE_INVALIDATED_VERSION_CHANGE",
        )
        self.assertTrue(demo_out["step_4_post_update_recall"]["receipt_verified"])

        deg_out = self._run_cli(["degraded"])
        self.assertEqual(deg_out["mode"], "degraded")
        self.assertEqual(deg_out["scenario_count"], 5)
        by_sc = {item["scenario_id"]: item for item in deg_out["scenarios"]}
        self.assertEqual(by_sc["dirty_all_moratorium_blocked"]["status_code"], "ALL_MORATORIUM_BLOCKED")
        self.assertEqual(by_sc["boundary_opening_second"]["status_code"], "OK")
        self.assertIn("LOT-ZS-001", by_sc["boundary_opening_second"]["released_lot_ids"])
        self.assertEqual(by_sc["zero_match_nonexistent_species"]["status_code"], "NO_CANDIDATE_MATCH")
        self.assertTrue(all(item["receipt_verified"] for item in deg_out["scenarios"]))

    def test_cli_update_ban_update_stock_recall_and_audit_flow(self) -> None:
        cli_db = str(Path(self.tmp.name) / "cli_flow.sqlite3")
        r1 = self._run_cli(
            [
                "--db", cli_db,
                "recall",
                "--query", "东海 大黄花 600-800g 活鲜",
                "--as-of", "2026-06-15T08:00:00Z",
                "--max-km", "750",
                "--min-kg", "10",
            ]
        )
        self.assertEqual(r1["rerank_result"]["cache_status"], "CACHE_MISS")
        receipt_id = r1["audit_receipt"]["receipt_id"]

        ban_res = self._run_cli(
            [
                "--db", cli_db,
                "update-ban",
                "--file", str(self.root / "sample_data" / "moratorium_update_pack.json"),
            ]
        )
        self.assertEqual(ban_res["updated_count"], 2)

        stock_res = self._run_cli(
            [
                "--db", cli_db,
                "update-stock",
                "--tank-id", "TANK-ND-M5",
                "--lot-id", "LOT-ND-012",
                "--available-kg", "3.0",
                "--oxygen-mg-l", "4.9",
                "--status", "degraded",
            ]
        )
        self.assertEqual(stock_res["lot_id"], "LOT-ND-012")

        r2 = self._run_cli(
            [
                "--db", cli_db,
                "recall",
                "--query", "东海 大黄花 600-800g 活鲜",
                "--as-of", "2026-06-15T08:00:00Z",
                "--max-km", "750",
                "--min-kg", "10",
            ]
        )
        self.assertEqual(r2["rerank_result"]["cache_status"], "CACHE_INVALIDATED_VERSION_CHANGE")
        self.assertNotIn("LOT-ND-002", r2["audit_receipt"]["released_lot_ids"])

        audit_res = self._run_cli(["--db", cli_db, "audit", "--receipt-id", receipt_id])
        self.assertTrue(audit_res["found"])
        self.assertTrue(audit_res["verified"])

    def test_http_dispatch_all_routes_and_error_handling(self) -> None:
        code, health = dispatch_request(self.service, "GET", "/healthz")
        self.assertEqual(code, 200)
        self.assertEqual(health["status"], "ok")

        code, routes = dispatch_request(self.service, "GET", "/routes")
        self.assertEqual(code, 200)
        self.assertGreaterEqual(len(routes["routes"]), 8)

        recall_body = json.dumps(
            {
                "raw_query": "东海 大黄花 600-800g 活鲜",
                "as_of": "2026-06-15T08:00:00Z",
                "max_delivery_km": 750.0,
                "min_order_kg": 10.0,
            }
        ).encode("utf-8")
        code, recall_res = dispatch_request(self.service, "POST", "/api/recall", recall_body)
        self.assertEqual(code, 200)
        self.assertEqual(recall_res["rerank_result"]["status_code"], "OK")
        rid = recall_res["audit_receipt"]["receipt_id"]

        code, audit_res = dispatch_request(self.service, "GET", f"/api/audit/{rid}")
        self.assertEqual(code, 200)
        self.assertTrue(audit_res["verified"])

        code, ver = dispatch_request(self.service, "GET", "/api/state/version")
        self.assertEqual(code, 200)
        self.assertIn("policy_digest", ver)

        code, _ = dispatch_request(self.service, "GET", "/api/audit/AUD-NONEXISTENT")
        self.assertEqual(code, 404)

        code, _ = dispatch_request(self.service, "POST", "/api/moratorium/orders", b"{}")
        self.assertEqual(code, 400)

    def test_http_cross_module_version_propagation_invalidates_stale_cache(self) -> None:
        """TRAP-54：经 HTTP 接口发布禁渔令与缺氧告警后，版本摘要跨模块传播并自动失效陈旧缓存。"""
        query_body = json.dumps(
            {
                "raw_query": "东海 大黄花 500-900g 活鲜",
                "as_of": "2026-06-15T08:00:00Z",
                "max_delivery_km": 750.0,
                "min_order_kg": 10.0,
            }
        ).encode("utf-8")
        _, r1 = dispatch_request(self.service, "POST", "/api/recall", query_body)
        self.assertEqual(r1["rerank_result"]["cache_status"], "CACHE_MISS")
        _, r2 = dispatch_request(self.service, "POST", "/api/recall", query_body)
        self.assertEqual(r2["rerank_result"]["cache_status"], "CACHE_HIT")

        ban_body = json.dumps(
            {
                "order_id": "MOR-ECS-REDTIDE-2026-02",
                "version": 2,
                "title": "东海赤潮封港",
                "sea_zone": "东海",
                "species_scope": ["大黄鱼"],
                "origin_scope": ["*"],
                "gear_scope": ["*"],
                "action": "BLOCK",
                "reason_code": "RED_TIDE_CLOSURE",
                "priority": 150,
                "start_at": "2026-06-10T00:00:00Z",
                "end_at": "2026-06-25T00:00:00Z",
            }
        ).encode("utf-8")
        code, ban_out = dispatch_request(self.service, "POST", "/api/moratorium/orders", ban_body)
        self.assertEqual(code, 200)
        self.assertGreaterEqual(ban_out["overlap_count"], 1)

        stock_body = json.dumps(
            {
                "tank_id": "TANK-ND-M5",
                "lot_id": "LOT-ND-012",
                "available_kg": 2.0,
                "oxygen_mg_l": 4.9,
                "tank_status": "degraded",
            }
        ).encode("utf-8")
        code, _ = dispatch_request(self.service, "POST", "/api/tanks/stock", stock_body)
        self.assertEqual(code, 200)

        _, r3 = dispatch_request(self.service, "POST", "/api/recall", query_body)
        self.assertEqual(r3["rerank_result"]["cache_status"], "CACHE_INVALIDATED_VERSION_CHANGE")
        self.assertEqual(r3["rerank_result"]["status_code"], "ALL_FULFILLMENT_REJECTED")
        self.assertEqual(r3["audit_receipt"]["released_lot_ids"], [])

    def test_dirty_degraded_scenarios_pit_and_boundary_safety(self) -> None:
        """联合校验 TRAP-23、TRAP-42、TRAP-43 在端到端流水线中的行为一致性。"""
        # 开渔首秒放行野捕大黄鱼
        open_env = self.service.execute_query(
            {
                "raw_query": "东海 大黄花 600-800g 活鲜",
                "as_of": "2026-09-16T12:00:00Z",
                "max_delivery_km": 650.0,
                "min_order_kg": 10.0,
            },
            use_cache=False,
        )
        self.assertEqual(open_env.rerank_result["status_code"], "OK")
        self.assertIn("LOT-ZS-001", open_env.audit_receipt.released_lot_ids)

        # 缺失时间戳 + 低溶氧对虾 + 过期池皮皮虾 -> 安全返回 ALL_FULFILLMENT_REJECTED 或 ALL_MORATORIUM_BLOCKED
        dirty_env = self.service.execute_query(
            {
                "raw_query": "青岛 海捕对虾 皮皮虾 活鲜",
                "as_of": "",
                "buyer_lat": 36.0671,
                "buyer_lon": 120.3826,
                "max_delivery_km": 500.0,
                "min_order_kg": 8.0,
            },
            use_cache=False,
        )
        self.assertIn(
            dirty_env.rerank_result["status_code"],
            {"ALL_MORATORIUM_BLOCKED", "ALL_FULFILLMENT_REJECTED"},
        )
        self.assertIn("MISSING_AS_OF_FALLBACK_DEFAULT", dirty_env.audit_receipt.warnings)

    def test_overlaps_http_endpoint_detects_published_conflicts(self) -> None:
        update_pack = json.loads(
            (self.root / "sample_data" / "moratorium_update_pack.json").read_text(encoding="utf-8")
        )
        for order in update_pack["orders"]:
            self.service.fence_service.publish_order(order)
        code, ov = dispatch_request(self.service, "GET", "/api/moratorium/overlaps")
        self.assertEqual(code, 200)
        self.assertGreaterEqual(ov["overlap_count"], 2)


if __name__ == "__main__":
    unittest.main()
