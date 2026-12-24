"""特征分区（Down-skin / Up-skin / Thin-wall / Core）与滑动窗口内存管理单元测试。"""

from __future__ import annotations

import os
import sys

from shapely.geometry import MultiPolygon, box

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.make_sample_cli import (
    build_archetype1_planar_topology,
    build_archetype2_overhang_bracket,
    write_ascii_cli,
)
from solidifyx.geometry.cli_loader import build_global_z_grid, index_cli_file, map_index_to_global_layers
from solidifyx.geometry.geometry_ops import SlidingSliceWindow, _extract_thin_wall_region, classify_layer_zones
from solidifyx.models import PartConfig


def test_angle_tolerance_suppresses_steep_wall_and_detects_overhang_upskin(tmp_path) -> None:
    """验证 75° 陡壁不产生假 Down-skin 碎条，而缓倾悬垂翼与顶部退台准确进入 Down/Up-skin。"""
    layers, _ = build_archetype2_overhang_bracket()
    cli_path = write_ascii_cli(str(tmp_path / "arch2.cli"), layers)
    idx = index_cli_file(cli_path)
    z_grid = build_global_z_grid([idx], fallback_thickness_um=30.0)
    spans = map_index_to_global_layers(idx, z_grid)
    window = SlidingSliceWindow(cli_index=idx, layer_spans=spans)

    cfg = PartConfig(
        part_id=1,
        geometry_source="cli",
        cli_file_path=cli_path,
        layer_start=1,
        layer_end=6,
        switch_adaptive_zoning=1,
        downskin_layers=1,
        upskin_layers=1,
        overhang_angle_threshold_deg=45.0,
        min_skin_width_mm=0.15,
        thinwall_threshold_mm=0.25,
    )

    # 第 1 层着陆基板：无 Down-skin，非顶面无 Up-skin
    _, z1 = classify_layer_zones(window, cfg, 1, z_grid.layer_thickness_um)
    assert z1.downskin.is_empty
    assert z1.upskin.is_empty

    # 第 3 层：左侧 75° 陡壁在 45° 容差内不应出现 Down-skin，右侧外挑翼必为 Down-skin
    _, z3 = classify_layer_zones(window, cfg, 3, z_grid.layer_thickness_um)
    assert not z3.downskin.is_empty
    assert z3.downskin.bounds[0] > 0.0, f"左侧陡壁误判产生了 Down-skin: bounds={z3.downskin.bounds}"

    # 第 4 层：上方第 5 层顶部内收 3 mm，第 4 层形成大面积 Up-skin 台阶
    _, z4 = classify_layer_zones(window, cfg, 4, z_grid.layer_thickness_um)
    assert not z4.upskin.is_empty and z4.upskin.area > 5.0

    # 第 6 层：整层为顶层盖面，Up-skin 面积占主导
    _, z6 = classify_layer_zones(window, cfg, 6, z_grid.layer_thickness_um)
    assert not z6.upskin.is_empty and z6.upskin.area > 30.0


def test_thinwall_and_sharp_wedge_extraction_without_double_contour(tmp_path) -> None:
    """验证 90° 厚方块零误切薄壁，而 0.26 mm 薄肋与 24° 锐角被精确剥离至 Thin-wall 域。"""
    cfg = PartConfig(part_id=1, geometry_source="cli", thinwall_threshold_mm=0.25)

    # 1) 常规 10x10 mm 直角方块：不应误判出任何薄壁碎片
    square = MultiPolygon([box(-5.0, -5.0, 5.0, 5.0)])
    sq_thin, sq_thick = _extract_thin_wall_region(square, cfg)
    assert sq_thin.is_empty
    assert abs(sq_thick.area - 100.0) < 1e-4

    # 2) 算例 1（0.26 mm 薄肋 + 24° 锐角）
    cli_path = write_ascii_cli(str(tmp_path / "arch1.cli"), build_archetype1_planar_topology())
    idx = index_cli_file(cli_path)
    z_grid = build_global_z_grid([idx], fallback_thickness_um=30.0)
    spans = map_index_to_global_layers(idx, z_grid)
    window = SlidingSliceWindow(cli_index=idx, layer_spans=spans)
    cfg.cli_file_path = cli_path
    cfg.layer_start = 1
    cfg.layer_end = 5

    _, z3 = classify_layer_zones(window, cfg, 3, z_grid.layer_thickness_um)
    assert not z3.thinwall.is_empty
    # 左侧锐角延伸至 -12.5，右侧薄肋延伸至 +11.5，均应落入 thinwall
    assert z3.thinwall.bounds[0] < -9.0
    assert z3.thinwall.bounds[2] > 9.0
    # 剥壳净填充域不应在未授权重叠范围之外重复覆盖薄壁核心区
    assert z3.infill_domain.intersection(z3.thinwall).area < z3.thinwall.area * 0.35


def test_sliding_slice_window_eviction(tmp_path) -> None:
    """验证 12 层连续扫描推进时 SlidingSliceWindow 缓存始终不超过窗口上限 m_down + m_up + 1。"""
    layers = {}
    for k in range(1, 13):
        z_mm = round(k * 0.030, 6)
        layers[z_mm] = [(1, [(-5.0, -5.0), (5.0, -5.0), (5.0, 5.0), (-5.0, 5.0), (-5.0, -5.0)])]
    cli_path = write_ascii_cli(str(tmp_path / "tall.cli"), layers)
    idx = index_cli_file(cli_path)
    z_grid = build_global_z_grid([idx], fallback_thickness_um=30.0)
    spans = map_index_to_global_layers(idx, z_grid)
    window = SlidingSliceWindow(cli_index=idx, layer_spans=spans)

    for k in range(1, 13):
        window.advance_to(k, m_down=1, m_up=1)
        assert window.cache_size <= 3
