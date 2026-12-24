"""CLI 2.0 双格式读取、奇偶深度嵌套拓扑重建与多文件全局 Z 网格对齐测试。"""

from __future__ import annotations

import os
import sys

from shapely.geometry import Point

# 允许测试直接导入 scripts/make_sample_cli.py
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.make_sample_cli import generate_default_samples
from solidifyx.geometry.cli_loader import (
    build_global_z_grid,
    index_cli_file,
    map_index_to_global_layers,
    read_cli_slice,
    reconstruct_multipolygon,
)


def test_ascii_and_binary_cli_equivalence(tmp_path) -> None:
    """验证同一复杂嵌套模型导出的 ASCII 与 Binary CLI 2.0 解析结果严格一致。"""
    samples = generate_default_samples(str(tmp_path))
    idx_ascii = index_cli_file(samples["ascii"])
    idx_bin = index_cli_file(samples["binary"])

    assert len(idx_ascii.layers) == len(idx_bin.layers) == 5
    assert abs(idx_ascii.xy_footprint.area - idx_bin.xy_footprint.area) < 1e-3

    for sp_a, sp_b in zip(idx_ascii.layers, idx_bin.layers):
        sl_a = read_cli_slice(idx_ascii, sp_a, global_layer=1)
        sl_b = read_cli_slice(idx_bin, sp_b, global_layer=1)
        assert abs(sl_a.solid_poly.area - sl_b.solid_poly.area) < 1e-3
        assert len(sl_a.solid_poly.geoms) == len(sl_b.solid_poly.geoms)


def test_three_level_odd_even_nesting_ignores_inverted_dir() -> None:
    """验证 3 级嵌套（外环 -> 孔洞 -> 孔中岛）即使轮廓顺序打乱仍能精准重建拓扑。"""
    outer = [(-10.0, -10.0), (10.0, -10.0), (10.0, 10.0), (-10.0, 10.0)]       # 面积 400
    hole = [(-6.0, -6.0), (-6.0, 6.0), (6.0, 6.0), (6.0, -6.0)]               # 面积 144
    inner_island = [(-2.0, -2.0), (2.0, -2.0), (2.0, 2.0), (-2.0, 2.0)]        # 面积 16

    # 故意按 孔 -> 岛 -> 外环 乱序传入
    mp = reconstruct_multipolygon([hole, inner_island, outer])
    assert len(mp.geoms) == 2
    assert abs(mp.area - (400.0 - 144.0 + 16.0)) < 1e-6
    assert mp.contains(Point(0.0, 0.0))      # 孔中岛实体区
    assert not mp.contains(Point(4.0, 0.0))  # 环形空腔孔洞区
    assert mp.contains(Point(8.0, 0.0))      # 最外环实体区


def test_global_z_grid_alignment_with_support_and_entity(tmp_path) -> None:
    """验证支撑 CLI（z=0.01,0.02）与实体 CLI（z=0.03..0.15）跨文件对齐至全局层 1..7。"""
    samples = generate_default_samples(str(tmp_path))
    idx_ent = index_cli_file(samples["ascii"])
    idx_sup = index_cli_file(samples["support"])

    z_grid = build_global_z_grid([idx_ent, idx_sup], fallback_thickness_um=30.0)
    assert z_grid.total_layers == 7
    # 前两层支撑间距 10 um，之后实体层间距 30 um
    assert z_grid.layer_thickness_um == [10.0, 10.0, 10.0, 30.0, 30.0, 30.0, 30.0]

    sup_map = map_index_to_global_layers(idx_sup, z_grid)
    ent_map = map_index_to_global_layers(idx_ent, z_grid)
    assert sorted(sup_map.keys()) == [1, 2]
    assert sorted(ent_map.keys()) == [3, 4, 5, 6, 7]
