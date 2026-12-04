"""禁渔期半开时间窗裁决、顺序无关显式优先级仲裁与多版本重叠窗口检测引擎。"""

from __future__ import annotations

from typing import Sequence

from seafood_recall_mesh.core.harbor_store import epoch_to_iso
from seafood_recall_mesh.dual_retriever.contracts import SeafoodLot
from seafood_recall_mesh.moratorium_fence.contracts import (
    MoratoriumOrder,
    MoratoriumVerdict,
    WindowOverlapConflict,
)


def is_in_half_open_window(as_of_epoch: int, start_epoch: int, end_epoch: int) -> bool:
    """严格判定半开区间 [start_epoch, end_epoch)：开渔首秒 end_epoch 不在禁渔窗内。"""
    return start_epoch <= as_of_epoch < end_epoch


def _scope_matches(scope: tuple[str, ...], value: str) -> bool:
    return "*" in scope or value in scope


def _scopes_intersect(scope_a: tuple[str, ...], scope_b: tuple[str, ...]) -> tuple[str, ...]:
    if "*" in scope_a and "*" in scope_b:
        return ("*",)
    if "*" in scope_a:
        return tuple(sorted(set(scope_b)))
    if "*" in scope_b:
        return tuple(sorted(set(scope_a)))
    common = sorted(set(scope_a) & set(scope_b))
    return tuple(common)


def _adjudication_sort_key(order: MoratoriumOrder) -> tuple[int, int, int, str]:
    """显式优先级仲裁全序键：优先级高者胜出；同优先级 BLOCK 优先于豁免；版本新者优先。"""
    action_severity = 0 if order.action == "BLOCK" else 1
    return (-order.priority, action_severity, -order.version, order.order_id)


def order_matches_lot(order: MoratoriumOrder, lot: SeafoodLot, as_of_epoch: int) -> bool:
    """判定单条禁渔/限规格/豁免通告在指定时刻是否命中目标货批。"""
    if not is_in_half_open_window(as_of_epoch, order.start_epoch, order.end_epoch):
        return False
    if order.sea_zone != "*" and order.sea_zone != lot.sea_zone:
        return False
    if not _scope_matches(order.species_scope, lot.species_canonical):
        return False
    if not _scope_matches(order.origin_scope, lot.origin_type):
        return False
    if not _scope_matches(order.gear_scope, lot.gear_type):
        return False
    if order.min_weight_g is not None and lot.unit_weight_g >= order.min_weight_g:
        return False
    return True


def adjudicate_lot(
    lot: SeafoodLot,
    orders: Sequence[MoratoriumOrder],
    as_of_epoch: int,
) -> MoratoriumVerdict:
    """对单个货批汇总所有命中通告并按显式优先级进行顺序无关裁决。"""
    matched = [order for order in orders if order_matches_lot(order, lot, as_of_epoch)]
    if not matched:
        return MoratoriumVerdict(
            lot_id=lot.lot_id,
            allowed=True,
            decision_action="ALLOW_DEFAULT",
            reason_code="CLEAR_NO_RESTRICTION",
            winning_order_id=None,
            winning_priority=0,
            matched_order_ids=(),
            explanation="当前履约时刻无生效禁渔或限规格通告命中",
        )

    ordered = sorted(matched, key=_adjudication_sort_key)
    winner = ordered[0]
    allowed = winner.action != "BLOCK"
    matched_keys = tuple(f"{o.order_id}@v{o.version}" for o in ordered)
    summary_verb = "放行" if allowed else "拦截"
    explanation = (
        f"命中 {len(ordered)} 条通告，按优先级裁决由 {winner.order_id}@v{winner.version}"
        f"(priority={winner.priority}, action={winner.action}) 胜出并{summary_verb}"
    )
    return MoratoriumVerdict(
        lot_id=lot.lot_id,
        allowed=allowed,
        decision_action=winner.action,
        reason_code=winner.reason_code,
        winning_order_id=f"{winner.order_id}@v{winner.version}",
        winning_priority=winner.priority,
        matched_order_ids=matched_keys,
        explanation=explanation,
    )


def detect_window_overlaps(
    orders: Sequence[MoratoriumOrder],
) -> tuple[WindowOverlapConflict, ...]:
    """检测多条或多版本禁渔通告在同海域、同品种范围上的半开时间窗重叠冲突。"""
    normalized = sorted(orders, key=lambda o: (o.order_id, o.version))
    conflicts: list[WindowOverlapConflict] = []
    total = len(normalized)
    for i in range(total):
        oa = normalized[i]
        for j in range(i + 1, total):
            ob = normalized[j]
            if oa.sea_zone != "*" and ob.sea_zone != "*" and oa.sea_zone != ob.sea_zone:
                continue
            common_species = _scopes_intersect(oa.species_scope, ob.species_scope)
            if not common_species:
                continue
            common_origin = _scopes_intersect(oa.origin_scope, ob.origin_scope)
            if not common_origin:
                continue
            ov_start = max(oa.start_epoch, ob.start_epoch)
            ov_end = min(oa.end_epoch, ob.end_epoch)
            # 严格半开区间重叠判定：[t1, t2) 与 [t2, t3) 相接不算重叠
            if ov_start >= ov_end:
                continue

            if oa.order_id == ob.order_id and oa.version != ob.version:
                kind = "SAME_ORDER_MULTI_VERSION_OVERLAP"
            elif oa.action != ob.action:
                kind = "ACTION_CONFLICT_OVERLAP"
            elif oa.priority == ob.priority:
                kind = "EQUAL_PRIORITY_AMBIGUITY"
            else:
                kind = "STACKED_RESTRICTION_OVERLAP"

            winner = sorted((oa, ob), key=_adjudication_sort_key)[0]
            zone_label = oa.sea_zone if oa.sea_zone != "*" else ob.sea_zone
            conflicts.append(
                WindowOverlapConflict(
                    order_a_key=f"{oa.order_id}@v{oa.version}",
                    order_b_key=f"{ob.order_id}@v{ob.version}",
                    sea_zone=zone_label,
                    overlap_species=common_species,
                    overlap_start_at=epoch_to_iso(ov_start),
                    overlap_end_at=epoch_to_iso(ov_end),
                    conflict_kind=kind,
                    winning_order_key=f"{winner.order_id}@v{winner.version}",
                )
            )
    return tuple(conflicts)
