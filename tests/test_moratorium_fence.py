"""M4 moratorium_fence 单元测试：TRAP-19 显式优先级裁决、TRAP-23 半开时间窗与 TRAP-25 重叠检测。"""

from __future__ import annotations

import itertools
from pathlib import Path
import tempfile
import unittest

from seafood_recall_mesh.catch_query import CatchQueryRequest, CatchQueryService
from seafood_recall_mesh.core import HarborStore, iso_to_epoch, load_policy_config
from seafood_recall_mesh.dual_retriever import DualRetrieverService
from seafood_recall_mesh.moratorium_fence import MoratoriumFenceService, MoratoriumOrder


class TestMoratoriumFence(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[1]
        self.tmp = tempfile.TemporaryDirectory()
        self.store = HarborStore(Path(self.tmp.name) / "fence_test.sqlite3")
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
        self.fence = MoratoriumFenceService(self.store)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_trap19_priority_adjudication_order_independent(self) -> None:
        """TRAP-19：多条禁渔/豁免/限规格/应急赤潮通告同时命中同一货批，打乱规则顺序裁决结果完全不变。"""
        lot_xs_small = self.retriever.get_lot("LOT-XS-003")
        assert lot_xs_small is not None
        orders = [
            MoratoriumOrder(
                order_id="R-GENERAL-BAN",
                version=1,
                title="通用禁售",
                sea_zone="东海",
                species_scope=("*",),
                origin_scope=("*",),
                gear_scope=("*",),
                min_weight_g=None,
                action="BLOCK",
                reason_code="MORATORIUM_ZONE_BAN",
                priority=100,
                start_at="2026-05-01T12:00:00Z",
                end_at="2026-09-16T12:00:00Z",
                start_epoch=iso_to_epoch("2026-05-01T12:00:00Z"),
                end_epoch=iso_to_epoch("2026-09-16T12:00:00Z"),
            ),
            MoratoriumOrder(
                order_id="R-AQUA-EXEMPT",
                version=1,
                title="养殖豁免",
                sea_zone="东海",
                species_scope=("大黄鱼",),
                origin_scope=("aquaculture",),
                gear_scope=("*",),
                min_weight_g=None,
                action="ALLOW_EXEMPT",
                reason_code="PERMIT_EXEMPT_PASS",
                priority=110,
                start_at="2026-05-01T12:00:00Z",
                end_at="2026-09-16T12:00:00Z",
                start_epoch=iso_to_epoch("2026-05-01T12:00:00Z"),
                end_epoch=iso_to_epoch("2026-09-16T12:00:00Z"),
            ),
            MoratoriumOrder(
                order_id="R-SIZE-LIMIT",
                version=1,
                title="幼鱼限规格",
                sea_zone="东海",
                species_scope=("大黄鱼",),
                origin_scope=("*",),
                gear_scope=("*",),
                min_weight_g=350,
                action="BLOCK",
                reason_code="SIZE_UNDER_LIMIT",
                priority=125,
                start_at="2026-01-01T00:00:00Z",
                end_at="2027-01-01T00:00:00Z",
                start_epoch=iso_to_epoch("2026-01-01T00:00:00Z"),
                end_epoch=iso_to_epoch("2027-01-01T00:00:00Z"),
            ),
            MoratoriumOrder(
                order_id="R-RED-TIDE",
                version=2,
                title="赤潮应急封港",
                sea_zone="东海",
                species_scope=("大黄鱼",),
                origin_scope=("*",),
                gear_scope=("*",),
                min_weight_g=None,
                action="BLOCK",
                reason_code="RED_TIDE_CLOSURE",
                priority=150,
                start_at="2026-06-10T00:00:00Z",
                end_at="2026-06-25T00:00:00Z",
                start_epoch=iso_to_epoch("2026-06-10T00:00:00Z"),
                end_epoch=iso_to_epoch("2026-06-25T00:00:00Z"),
            ),
        ]
        q = self.query_svc.normalize(
            CatchQueryRequest(raw_query="东海 大黄鱼", as_of="2026-06-15T08:00:00Z")
        )
        baseline = self.fence.evaluate_lots([lot_xs_small], q, orders_override=orders).verdicts[0]
        self.assertFalse(baseline.allowed)
        self.assertEqual(baseline.reason_code, "RED_TIDE_CLOSURE")
        self.assertEqual(baseline.winning_order_id, "R-RED-TIDE@v2")

        for perm in itertools.permutations(orders):
            v = self.fence.evaluate_lots([lot_xs_small], q, orders_override=list(perm)).verdicts[0]
            self.assertEqual(v, baseline)

    def test_trap19_equal_priority_block_overrides_exempt(self) -> None:
        """TRAP-19：同优先级下 BLOCK 保守优先于 ALLOW_EXEMPT，且不受顺序影响。"""
        lot_nd = self.retriever.get_lot("LOT-ND-002")
        assert lot_nd is not None
        o_allow = MoratoriumOrder(
            "O-ALLOW", 1, "豁免", "东海", ("大黄鱼",), ("aquaculture",), ("*",), None,
            "ALLOW_EXEMPT", "PERMIT_EXEMPT_PASS", 120,
            "2026-05-01T12:00:00Z", "2026-09-16T12:00:00Z",
            iso_to_epoch("2026-05-01T12:00:00Z"), iso_to_epoch("2026-09-16T12:00:00Z"),
        )
        o_block = MoratoriumOrder(
            "O-BLOCK", 1, "禁售", "东海", ("大黄鱼",), ("aquaculture",), ("*",), None,
            "BLOCK", "EMERGENCY_HOLD", 120,
            "2026-05-01T12:00:00Z", "2026-09-16T12:00:00Z",
            iso_to_epoch("2026-05-01T12:00:00Z"), iso_to_epoch("2026-09-16T12:00:00Z"),
        )
        q = self.query_svc.normalize(CatchQueryRequest("东海 大黄鱼", as_of="2026-06-15T08:00:00Z"))
        v1 = self.fence.evaluate_lots([lot_nd], q, orders_override=[o_allow, o_block]).verdicts[0]
        v2 = self.fence.evaluate_lots([lot_nd], q, orders_override=[o_block, o_allow]).verdicts[0]
        self.assertEqual(v1, v2)
        self.assertFalse(v1.allowed)
        self.assertEqual(v1.reason_code, "EMERGENCY_HOLD")

    def test_trap23_half_open_window_opening_second_released(self) -> None:
        """TRAP-23：禁渔半开时间窗 [start, end) 精确校验，开渔首秒 end_at 放行不误杀。"""
        wild_lot = self.retriever.get_lot("LOT-ZS-001")
        assert wild_lot is not None

        before_start = self.query_svc.normalize(
            CatchQueryRequest("东海 大黄鱼", as_of="2026-05-01T11:59:59Z")
        )
        at_start = self.query_svc.normalize(
            CatchQueryRequest("东海 大黄鱼", as_of="2026-05-01T12:00:00Z")
        )
        before_end = self.query_svc.normalize(
            CatchQueryRequest("东海 大黄鱼", as_of="2026-09-16T11:59:59Z")
        )
        at_open_second = self.query_svc.normalize(
            CatchQueryRequest("东海 大黄鱼", as_of="2026-09-16T12:00:00Z")
        )

        self.assertTrue(self.fence.evaluate_lots([wild_lot], before_start).verdicts[0].allowed)
        self.assertFalse(self.fence.evaluate_lots([wild_lot], at_start).verdicts[0].allowed)
        self.assertFalse(self.fence.evaluate_lots([wild_lot], before_end).verdicts[0].allowed)
        open_verdict = self.fence.evaluate_lots([wild_lot], at_open_second).verdicts[0]
        self.assertTrue(open_verdict.allowed)
        self.assertEqual(open_verdict.reason_code, "CLEAR_NO_RESTRICTION")

    def test_trap25_overlapping_window_detection_and_adjacent_non_overlap(self) -> None:
        """TRAP-25：检测多版本/跨通告生效时间窗重叠并标记冲突，相邻半开区间不误报。"""
        o1 = MoratoriumOrder(
            "MOR-SCS-TEST", 1, "一期禁渔", "南海", ("锦绣龙虾",), ("wild",), ("*",), None,
            "BLOCK", "MORATORIUM_ZONE_BAN", 100,
            "2026-05-01T12:00:00Z", "2026-08-16T12:00:00Z",
            iso_to_epoch("2026-05-01T12:00:00Z"), iso_to_epoch("2026-08-16T12:00:00Z"),
        )
        o2_overlap = MoratoriumOrder(
            "MOR-SCS-TEST", 2, "二期延后", "南海", ("锦绣龙虾",), ("wild",), ("*",), None,
            "BLOCK", "SPECIES_EXTENDED_BAN", 130,
            "2026-08-01T00:00:00Z", "2026-09-01T00:00:00Z",
            iso_to_epoch("2026-08-01T00:00:00Z"), iso_to_epoch("2026-09-01T00:00:00Z"),
        )
        o3_adjacent = MoratoriumOrder(
            "MOR-SCS-ADJ", 1, "首尾相接测试期", "南海", ("锦绣龙虾",), ("wild",), ("*",), None,
            "BLOCK", "PHASE_2_BAN", 110,
            "2026-08-16T12:00:00Z", "2026-09-15T00:00:00Z",
            iso_to_epoch("2026-08-16T12:00:00Z"), iso_to_epoch("2026-09-15T00:00:00Z"),
        )

        # o1 与 o3_adjacent 刚好在 2026-08-16T12:00:00Z 首尾相接，半开区间不应判定重叠
        adj_conflicts = self.fence.inspect_overlaps([o1, o3_adjacent])
        self.assertEqual(len(adj_conflicts), 0)

        # o1 与 o2_overlap 在 [2026-08-01T00:00:00Z, 2026-08-16T12:00:00Z) 重叠
        ov_conflicts = self.fence.inspect_overlaps([o1, o2_overlap])
        self.assertEqual(len(ov_conflicts), 1)
        self.assertEqual(ov_conflicts[0].conflict_kind, "SAME_ORDER_MULTI_VERSION_OVERLAP")
        self.assertEqual(ov_conflicts[0].overlap_start_at, "2026-08-01T00:00:00Z")
        self.assertEqual(ov_conflicts[0].overlap_end_at, "2026-08-16T12:00:00Z")
        self.assertEqual(ov_conflicts[0].winning_order_key, "MOR-SCS-TEST@v2")

    def test_size_limit_blocks_undersized_aquaculture_lot(self) -> None:
        lot_xs = self.retriever.get_lot("LOT-XS-003")
        lot_nd = self.retriever.get_lot("LOT-ND-002")
        assert lot_xs is not None and lot_nd is not None
        q = self.query_svc.normalize(CatchQueryRequest("东海 大黄鱼", as_of="2026-06-15T08:00:00Z"))
        report = self.fence.evaluate_lots([lot_xs, lot_nd], q)
        vmap = report.verdict_by_lot()
        self.assertFalse(vmap["LOT-XS-003"].allowed)
        self.assertEqual(vmap["LOT-XS-003"].reason_code, "SIZE_UNDER_LIMIT")
        self.assertTrue(vmap["LOT-ND-002"].allowed)
        self.assertEqual(vmap["LOT-ND-002"].reason_code, "PERMIT_EXEMPT_PASS")

    def test_publish_order_bumps_policy_digest_and_reports_overlaps(self) -> None:
        before = self.store.get_state_digests()["policy_digest"]
        res = self.fence.publish_order(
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
        after = res["state_digests"]["policy_digest"]
        self.assertNotEqual(before, after)
        self.assertGreaterEqual(res["overlap_count"], 1)


if __name__ == "__main__":
    unittest.main()
