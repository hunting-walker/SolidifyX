"""Stage 2 审计修复回归测试：规则校验、重规划一致性、回形线无裂隙、分岛轮序、薄壁与热控。"""

from __future__ import annotations

import math

import pytest
from shapely.geometry import LineString, Polygon, box
from shapely.ops import unary_union

from solidifyx.models import PartConfig, ScanVector
from solidifyx.engine.override_rules import apply_batch_edit_to_vectors
from solidifyx.planner.hatch_line import plan_partitioned_line_hatch
from solidifyx.planner.hatch_spiral import plan_rect_spiral_hatch
from solidifyx.planner.hatch_spot import _generate_rect_spot_rounds
from solidifyx.planner.optimizer import optimize_scan_path
from solidifyx.planner.region_replan import split_zone_by_region_rules
from solidifyx.planner.thermal_control import apply_short_vector_and_thermal_control
from solidifyx.planner.thin_wall import _extend_leaf_chains, plan_thin_wall_zone
from solidifyx.engine.region_rules import OverrideRuleSet, RegionStrategyRule, apply_direction_and_order


def test_override_ruleset_rejects_bad_enum_and_nan() -> None:
    with pytest.raises(ValueError):
        OverrideRuleSet.from_dict({
            "roi_rules": [{
                "part_id": 1, "layer_start": 1, "layer_end": 2,
                "xmin_mm": 0, "xmax_mm": 1, "ymin_mm": 0, "ymax_mm": 1,
                "vector_kind": "bogus",
            }]
        })
    with pytest.raises(ValueError):
        OverrideRuleSet.from_dict({
            "region_strategy_rules": [{
                "part_id": 1, "layer_start": 1, "layer_end": 2,
                "power_w": math.nan,
            }]
        })


def test_reverse_order_preserves_round_tail_wait() -> None:
    vecs = [
        ScanVector(0, 0, 1, 0, 100, 500, after_wait_s=0.0, vec_id=1, exec_order=1, round_id=1),
        ScanVector(0, 1, 1, 1, 100, 500, after_wait_s=0.0, vec_id=2, exec_order=2, round_id=1),
        ScanVector(0, 2, 1, 2, 100, 500, after_wait_s=0.05, vec_id=3, exec_order=3, round_id=1),
    ]
    apply_direction_and_order(vecs, [0, 1, 2], reverse_order=True)
    assert [v.vec_id for v in vecs] == [3, 2, 1]
    assert vecs[0].after_wait_s == pytest.approx(0.0)
    assert vecs[-1].after_wait_s == pytest.approx(0.05)


def test_batch_edit_prevalidates_spot_scale_without_partial_mutation() -> None:
    vecs = [
        ScanVector(0, 0, 1, 0, 100, 500, is_spot=False, vec_id=1, exec_order=1),
        ScanVector(2, 0, 2, 0, 100, 5.0, is_spot=True, vec_id=2, exec_order=2),
    ]
    with pytest.raises(ValueError, match="超限|上限"):
        apply_batch_edit_to_vectors(vecs, [0, 1], power_mode="set", power_val=200.0, speed_mode="scale", speed_val=3.0)
    # 校验失败后第 1 条向量不应被提前改写
    assert vecs[0].power_w == pytest.approx(100.0)
    assert vecs[0].speed_or_dwell == pytest.approx(500.0)


@pytest.mark.parametrize("wx,hy", [(3.5, 3.5), (5.5, 3.5), (3.5, 5.5), (5.4, 3.2), (3.2, 5.4)])
def test_rect_spiral_has_no_central_unmelted_slit(wx: float, hy: float) -> None:
    h = 0.2
    cfg = PartConfig(
        part_id=1, geometry_source="rect", sample_size_x_mm=wx * h, sample_size_y_mm=hy * h,
        line_offset_hatch_mm=h, switch_contour=0, melt_strategy=4,
    )
    vecs = plan_rect_spiral_hatch(cfg, layer_num=1)
    assert vecs
    covered = unary_union([LineString([(v.x1, v.y1), (v.x2, v.y2)]).buffer(0.55 * h, cap_style=1) for v in vecs])
    rect = box(-0.5 * wx * h, -0.5 * hy * h, 0.5 * wx * h, 0.5 * hy * h)
    uncovered = rect.difference(covered)
    assert uncovered.area < 0.02 * rect.area, f"wx={wx}, hy={hy}, uncovered={uncovered.area}"


def test_partitioned_line_hatch_orders_rounds_outer_and_rejects_tiny_offset() -> None:
    from shapely.geometry import MultiPolygon

    cfg = PartConfig(
        part_id=1, geometry_source="cli", line_offset_hatch_mm=0.2, line_order_hatch=2,
        switch_island_partition=1, island_size_mm=2.0, wait_after_round_s=0.05,
    )
    mp = MultiPolygon([box(0, 0, 4.5, 4.5)])
    vecs = plan_partitioned_line_hatch(mp, cfg, layer_num=1)
    r_seq = [v.round_id for v in vecs]
    assert r_seq == sorted(r_seq)

    bad_cfg = PartConfig(part_id=1, geometry_source="cli", line_offset_hatch_mm=0.001)
    with pytest.raises(ValueError):
        plan_partitioned_line_hatch(mp, bad_cfg, layer_num=1)


def test_rect_spot_rounds_include_large_shift_padding() -> None:
    cfg = PartConfig(
        part_id=1, geometry_source="rect", spot_offset_x_mm=0.5, spot_offset_y_mm=0.5,
        spot_order_x=1, spot_order_y=1, interlayer_offset_x_mm=10.0, interlayer_offset_y_mm=0.0,
    )
    rounds = _generate_rect_spot_rounds((0.0, 0.0, 2.0, 2.0), cfg, d_layer=1)
    assert rounds and rounds[0].shape[0] > 0


def test_region_split_overlap_does_not_invade_higher_priority_rule() -> None:
    from shapely.geometry import MultiPolygon

    base = MultiPolygon([box(0.0, 0.0, 10.0, 10.0)])
    r1 = RegionStrategyRule(part_id=1, layer_start=1, layer_end=1, xmin_mm=0.0, xmax_mm=6.0, ymin_mm=0.0, ymax_mm=10.0, overlap_mm=1.0)
    r2 = RegionStrategyRule(part_id=1, layer_start=1, layer_end=1, xmin_mm=5.0, xmax_mm=10.0, ymin_mm=0.0, ymax_mm=10.0, overlap_mm=0.0)
    _, slices = split_zone_by_region_rules(base, "core", [(0, r1), (1, r2)], default_overlap_mm=0.0)
    by_idx = {idx: poly for idx, _, poly in slices}
    assert by_idx[0].bounds[2] == pytest.approx(5.0, abs=1e-6)


def test_optimizer_separates_spot_and_line_blocks() -> None:
    cfg = PartConfig(part_id=1, geometry_source="cli", switch_tsp_sort=1, switch_upwind_sort=0)
    vecs = [
        ScanVector(0, 0, 1, 0, 100, 500, is_spot=False, zone="core", island_id=1, round_id=1),
        ScanVector(0.5, 0.5, 0.5, 0.5, 100, 0.002, is_spot=True, zone="core", island_id=1, round_id=1),
    ]
    out = optimize_scan_path(vecs, cfg)
    assert len(out) == 2
    assert {v.is_spot for v in out} == {True, False}


def test_thin_wall_only_extends_degree_1_leaves() -> None:
    poly = box(0, 0, 4, 2)
    chains = [([(0.5, 1.0), (2.0, 1.0)], True, False)]
    ext = _extend_leaf_chains(poly, chains, d_first=0.05)
    assert ext[0][0][0] < 0.5
    assert ext[0][1] == (2.0, 1.0)

    cfg = PartConfig(part_id=1, geometry_source="cli", thinwall_strategy="spot", wait_after_round_s=0.05)
    from shapely.geometry import MultiPolygon

    mp = MultiPolygon([box(0, 0, 0.02, 0.02), box(2, 0, 2.02, 0.02)])
    spots = plan_thin_wall_zone(mp, cfg, layer_num=1)
    assert len(spots) == 2
    assert spots[0].after_wait_s == pytest.approx(0.0)
    assert spots[-1].after_wait_s == pytest.approx(0.05)


def test_thermal_control_ceil_aligns_waits_and_checks_revisit() -> None:
    cfg = PartConfig(
        part_id=1, geometry_source="cli", switch_short_vec_control=1,
        thermal_relax_time_s=0.02, line_offset_hatch_mm=0.1,
    )
    vecs = [
        ScanVector(0.0, 0.0, 0.5, 0.0, 100, 1000, is_spot=False, zone="core"),
        ScanVector(5.0, 5.0, 5.5, 5.0, 100, 1000, is_spot=False, zone="core"),
        ScanVector(0.0, 0.05, 0.5, 0.05, 100, 1000, is_spot=False, zone="core"),
    ]
    out = apply_short_vector_and_thermal_control(vecs, cfg, time_decimals=4)
    assert out[1].after_wait_s > 0.0
    assert abs(out[1].after_wait_s * 1e4 - round(out[1].after_wait_s * 1e4)) < 1e-9
